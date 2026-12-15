"""One verified route, one decreasing reward ceiling and one shared deadline."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from eve_courier_optimizer.domain import CollateralMode, SolveResult
from eve_courier_optimizer.optimization.native_route_solver import (
    NativeRouteSolver,
    RewardSearchResult,
)
from eve_courier_optimizer.optimization.proof_certificate import (
    RewardSearchState,
    build_solve_result,
)
from eve_courier_optimizer.optimization.solver_config import SolveBudget, SolverConfig
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.exhaustive_optimum import solve_exhaustively
from eve_courier_optimizer.verification.route_replay import VerifiedRoute


@dataclass(frozen=True, slots=True)
class PhaseMeasurement:
    """Evidence after one phase of a solve, for developer benchmarks."""

    phase: str
    seconds: float
    reward: int | None
    ceiling: int | None
    states: int = 0
    exclusions: int = 0
    detail: str = ""


class RouteOptimizer:
    def __init__(
        self,
        problem: RouteProblem,
        graph: UniverseGraph,
        *,
        config: SolverConfig | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.problem = problem
        self.graph = graph
        self.config = config or SolverConfig()
        self.progress = progress
        self.steps: list[PhaseMeasurement] = []
        self._phase_start = 0.0

    def _record_phase(
        self,
        phase: str,
        search: RewardSearchState,
        states: int = 0,
        exclusions: int = 0,
        detail: str = "",
    ) -> None:
        now = time.perf_counter()
        reward = search.incumbent.quality[0] if search.incumbent else None
        self.steps.append(
            PhaseMeasurement(
                phase,
                now - self._phase_start,
                reward,
                search.upper_bound_units,
                states,
                exclusions,
                detail,
            )
        )
        self._phase_start = now

    def solve(self) -> SolveResult:
        self.steps.clear()
        started = self._phase_start = time.perf_counter()
        budget = SolveBudget(self.config.max_time_seconds)
        if self.progress:
            self.progress("Building a feasible route")
        problem = self.problem
        if problem.impossible_start:
            return build_solve_result(
                problem, RewardSearchState(None, None, "NATIVE_INFEASIBLE", proven_infeasible=True)
            )
        solver = NativeRouteSolver.from_problem(problem, self.graph)
        initial_route = solver.build_initial_route(deadline=budget.deadline)
        total_reward = problem.committed_reward_units + sum(
            j.reward_units for j in problem.contracts
        )
        search = RewardSearchState(initial_route, total_reward, "TIME_LIMIT")
        skip = solver.trip_flow_skip_reason
        relaxation_limit = 0.0 if skip else self.config.relaxation_time_seconds
        self._record_phase(
            "construct", search, detail=f"trip flow skipped ({skip})" if skip else ""
        )
        if search.reward_proven:
            search.solver_status = "TRIVIAL_BOUND_MATCHED"
        elif not budget.expired():
            native_start = time.perf_counter()
            self._run_reward_search(search, budget, solver, relaxation_limit)
            search.native_search_seconds = time.perf_counter() - native_start
            if relaxation_limit and not search.finished and not budget.expired():
                self._apply_trip_flow_bound(search, budget, solver)

        if search.reward_proven and not budget.expired():
            if self.config.minimize_finish_time_after_proof:
                assert search.incumbent is not None
                if self.progress:
                    self.progress("Reward proven. Checking for a shorter route")
                shorter, _ = solver.minimize_manifest_jumps(
                    search.incumbent, budget.remaining(self.config.secondary_time_seconds)
                )
                search.consider_route(shorter)
                self._record_phase("shorten", search)
            self._verify_with_exhaustive_search(search, budget)
        search.wall_time_seconds = time.perf_counter() - started
        return build_solve_result(problem, search)

    def _run_reward_search(
        self,
        search: RewardSearchState,
        budget: SolveBudget,
        solver: NativeRouteSolver,
        relaxation_limit: float,
    ) -> None:
        # A single lane is a packing problem. Otherwise use the wallet ceiling
        # and a verified starting route to prune the general exact search.
        packing_result = solver.solve_single_lane(search.incumbent, budget.remaining())
        if packing_result is not None:
            self._apply_verified_result(search, packing_result, "NATIVE_BATCH")
            self._record_phase("single_lane", search, packing_result.explored_states)
            return

        collateral_bound = solver.compute_collateral_bound(budget.remaining())
        if collateral_bound is not None:
            search.tighten_reward_bound(collateral_bound.upper_bound_units)
            self._record_phase("wallet", search)
        proposal = collateral_bound.proposed_contract_ids if collateral_bound else ()
        if search.incumbent and not search.reward_proven and not budget.expired():
            # More jobs than ports guarantees shared pickups. Otherwise only
            # spend time on repair when the wallet suggests a specific mix.
            selected_count = len(search.incumbent.selected_contract_ids)
            if proposal or selected_count > len(self.problem.endpoint_system_ids):
                self._improve_route(search, solver, proposal, budget.initial_repair_deadline())
        if search.reward_proven:
            search.solver_status = (
                "NATIVE_COLLATERAL_OPTIMAL" if collateral_bound else "TRIVIAL_BOUND_MATCHED"
            )
            return
        if not budget.expired():
            seconds = budget.exact_search_seconds(relaxation_limit)
            result = solver.maximize_reward(search.incumbent, seconds, self.config.num_workers)
            self._apply_verified_result(search, result)
            self._record_phase(
                "exact",
                search,
                result.explored_states,
                solver.infeasible_selection_count,
                result.strategy,
            )

    def _improve_route(
        self,
        search: RewardSearchState,
        solver: NativeRouteSolver,
        proposal: tuple[int, ...],
        deadline: float,
    ) -> None:
        assert search.upper_bound_units is not None
        candidate = solver.improve_route(
            search.incumbent,
            proposal,
            ceiling=search.upper_bound_units,
            seed=self.config.random_seed,
            deadline=deadline,
        )
        if candidate:
            search.consider_route(candidate)
        self._record_phase("repair", search)

    def _apply_verified_result(
        self, search: RewardSearchState, result: RewardSearchResult, status_prefix: str = "NATIVE"
    ) -> None:
        if result.complete and result.upper_bound_units is None:
            search.proven_infeasible = True
            search.upper_bound_units = None
            search.solver_status = status_prefix + "_INFEASIBLE"
            return
        if result.objective_units is not None:
            verified_route = VerifiedRoute.verify(
                self.problem, self.graph, result.visits, result.selected_contract_ids
            )
            if verified_route.quality[0] != result.objective_units:
                raise RuntimeError("native search disagrees with route replay")
            search.consider_route(verified_route)
        search.tighten_reward_bound(result.upper_bound_units)
        if search.reward_proven:
            search.solver_status = status_prefix + "_OPTIMAL"
        else:
            search.solver_status = "NATIVE_LIMIT"

    def _apply_trip_flow_bound(
        self, search: RewardSearchState, budget: SolveBudget, solver: NativeRouteSolver
    ) -> None:
        if self.progress:
            self.progress("Bounding reward and trying the proposed contracts")
        result = solver.compute_trip_flow_bound(
            search.incumbent,
            deadline=budget.deadline,
            limit=self.config.relaxation_time_seconds,
            seed=self.config.random_seed,
            workers=self.config.num_workers,
            log=self.config.log_search_progress,
        )
        search.trip_flow_bound = result
        if result.status_name == "INFEASIBLE":
            search.proven_infeasible = True
            search.upper_bound_units = None
            search.solver_status = "MASTER_INFEASIBLE"
        else:
            search.tighten_reward_bound(result.upper_bound_units)
        self._record_phase("system_bound", search, detail=result.status_name)
        if search.proven_infeasible:
            return
        if (
            result.proposed_task_indices
            and search.incumbent
            and not search.reward_proven
            and not budget.expired()
        ):
            proposal = solver.contract_ids_for_tasks(result.proposed_task_indices)
            self._improve_route(search, solver, proposal, budget.deadline)
        if result.upper_bound_units is not None:
            search.solver_status = (
                "MASTER_BOUND_MATCHED" if search.reward_proven else "MASTER_BOUND"
            )

    def _verify_with_exhaustive_search(
        self, search: RewardSearchState, budget: SolveBudget
    ) -> None:
        if (
            search.reward_proven
            and self.problem.constraints.collateral_mode is CollateralMode.LOCKED
            and not self.problem.active_shipments
            and not self.problem.constraints.required_system_ids
            and len(self.problem.contracts) <= self.config.independent_reference_limit
            and not budget.expired()
        ):
            reference = solve_exhaustively(
                self.problem,
                contract_limit=self.config.independent_reference_limit,
                deadline=budget.deadline,
            )
            if reference.complete and reference.objective_units != search.upper_bound_units:
                raise RuntimeError(
                    "Reward optimum disagrees with independent exhaustive reference solver: "
                    f"{search.upper_bound_units} != {reference.objective_units}"
                )
            search.reference_verified = reference.complete
            self._record_phase("reference", search)
