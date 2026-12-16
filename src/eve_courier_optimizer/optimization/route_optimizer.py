"""One verified route, one decreasing reward ceiling and one shared deadline."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from eve_courier_optimizer.domain import PlannedWaypoint, SolveResult, planned_visits
from eve_courier_optimizer.optimization.native_route_solver import NativeRouteSolver
from eve_courier_optimizer.optimization.proof_certificate import build_solve_result
from eve_courier_optimizer.optimization.reward_search import RewardSearchState
from eve_courier_optimizer.optimization.solver_config import SolveBudget, SolverConfig
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.exhaustive_optimum import (
    reference_skip_reason,
    solve_exhaustively,
)
from eve_courier_optimizer.verification.route_replay import VerifiedRoute, simulate_and_verify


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

    def solve(self, *, previous: SolveResult | None = None) -> SolveResult:
        """Maximize reward first. Shortening the same manifest cannot improve its reward."""
        self.steps.clear()
        started = time.perf_counter()
        self._phase_start = started
        budget = SolveBudget(self.config.max_time_seconds)
        search = RewardSearchState(self.problem)
        if search.proven_infeasible:
            return build_solve_result(search)

        if previous is not None and previous.certificate.feasibility_verified:
            self._replay_previous(search, previous)
        solver = NativeRouteSolver(self.problem, self.graph)
        self._construct_route(search, solver, budget)

        # The native search and the optional trip flow bound share one deadline.
        native_seconds = 0.0
        if not search.finished and not budget.expired():
            trip_flow_limit = (
                0.0 if solver.trip_flow_skip_reason else self.config.relaxation_time_seconds
            )
            native_start = time.perf_counter()
            self._search_native(search, solver, budget, trip_flow_limit)
            native_seconds = time.perf_counter() - native_start
            if trip_flow_limit and not search.finished and not budget.expired():
                self._apply_trip_flow_bound(search, solver, budget)

        if search.reward_proven:
            self._shorten_route(search, solver, budget)
            self._verify_with_exhaustive_search(search, budget)
        return build_solve_result(
            search,
            wall_time_seconds=time.perf_counter() - started,
            native_search_seconds=native_seconds,
        )

    def _replay_previous(self, search: RewardSearchState, previous: SolveResult) -> None:
        """Reuse only the visit order. The clock, available jobs or trip may have changed."""
        visits = planned_visits(previous.travel_legs)
        waypoints = {visit.system_id for visit in visits if isinstance(visit, PlannedWaypoint)}
        if not waypoints.issubset(self.problem.constraints.intermediate_waypoints):
            return
        selected = previous.selected_contract_ids
        if len(set(selected)) != len(selected):
            return
        replay = simulate_and_verify(self.problem, self.graph, visits, selected)
        if replay.report.valid:
            search.consider_route(VerifiedRoute(replay))
            self._record_phase("replay", search)

    def _construct_route(
        self, search: RewardSearchState, solver: NativeRouteSolver, budget: SolveBudget
    ) -> None:
        if self.progress:
            self.progress("Building a feasible route")
        route = solver.build_initial_route(deadline=budget.deadline)
        if route is not None:
            search.consider_route(route)
        reason = solver.trip_flow_skip_reason
        self._record_phase(
            "construct", search, detail=f"trip flow skipped ({reason})" if reason else ""
        )

    def _search_native(
        self,
        search: RewardSearchState,
        solver: NativeRouteSolver,
        budget: SolveBudget,
        trip_flow_limit: float,
    ) -> None:
        # A single lane is a packing problem. Otherwise use the wallet ceiling
        # and a verified starting route to prune the general exact search.
        packing_result = solver.solve_single_lane(search.incumbent, budget.remaining())
        if packing_result is not None:
            search.apply_native(packing_result)
            self._record_phase("single_lane", search, states=packing_result.explored_states)
            return

        self._improve_starting_route(search, solver, budget)
        if search.finished or budget.expired():
            return

        seconds = budget.exact_search_seconds(trip_flow_limit)
        starting_route = search.incumbent
        result = solver.maximize_reward(starting_route, seconds, self.config.num_workers)
        search.apply_native(result)
        self._record_phase(
            "exact",
            search,
            states=result.explored_states,
            exclusions=solver.infeasible_selection_count,
            detail=result.strategy,
        )

        if not search.finished and not budget.expired():
            search.bound_remaining_reward()
            self._record_phase("resources", search)
            if search.incumbent is not None and not search.finished and not budget.expired():
                self._improve_route(
                    search,
                    solver,
                    (),
                    budget.repair_deadline(),
                    workers=self.config.num_workers,
                    starting_route=starting_route,
                )

    def _improve_starting_route(
        self, search: RewardSearchState, solver: NativeRouteSolver, budget: SolveBudget
    ) -> None:
        wallet = solver.compute_collateral_bound(budget.remaining())
        if wallet is not None:
            search.apply_collateral(wallet)
            self._record_phase("wallet", search)
        if search.incumbent is None or search.finished or budget.expired():
            return

        # Repair can move a shared pickup or try a better combination of jobs.
        proposal = wallet.proposed_contract_ids if wallet else ()
        must_share_pickups = len(search.incumbent.selected_contract_ids) > len(
            self.problem.endpoint_system_ids
        )
        if proposal or must_share_pickups:
            self._improve_route(search, solver, proposal, budget.repair_deadline())

    def _improve_route(
        self,
        search: RewardSearchState,
        solver: NativeRouteSolver,
        proposal: tuple[int, ...],
        deadline: float,
        *,
        workers: int = 1,
        starting_route: VerifiedRoute | None = None,
    ) -> None:
        assert search.upper_bound_units is not None
        candidate = solver.improve_route(
            search.incumbent,
            proposal,
            ceiling=search.upper_bound_units,
            seed=self.config.random_seed,
            deadline=deadline,
            workers=workers,
            starting_route=starting_route,
        )
        if candidate:
            search.consider_route(candidate)
        self._record_phase("repair", search)

    def _apply_trip_flow_bound(
        self, search: RewardSearchState, solver: NativeRouteSolver, budget: SolveBudget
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
        search.apply_trip_flow(result)
        self._record_phase("trip_flow_bound", search, detail=result.status.value)
        if search.finished or budget.expired() or search.incumbent is None:
            return
        if result.proposed_contract_ids:
            self._improve_route(search, solver, result.proposed_contract_ids, budget.deadline)

    def _shorten_route(
        self, search: RewardSearchState, solver: NativeRouteSolver, budget: SolveBudget
    ) -> None:
        if not self.config.minimize_finish_time_after_proof or budget.expired():
            return
        assert search.incumbent is not None
        if self.progress:
            self.progress("Reward proven. Checking for a shorter route")
        seconds = budget.remaining(self.config.secondary_time_seconds)
        shorter, _ = solver.minimize_manifest_jumps(search.incumbent, seconds)
        search.consider_route(shorter)
        self._record_phase("shorten", search)

    def _verify_with_exhaustive_search(
        self, search: RewardSearchState, budget: SolveBudget
    ) -> None:
        limit = self.config.independent_reference_limit
        if budget.expired() or reference_skip_reason(search.problem, limit):
            return
        reference = solve_exhaustively(
            search.problem, contract_limit=limit, deadline=budget.deadline
        )
        search.check_reference(reference)
        self._record_phase("reference", search)

    def _record_phase(
        self,
        phase: str,
        search: RewardSearchState,
        states: int = 0,
        exclusions: int = 0,
        detail: str = "",
    ) -> None:
        now = time.perf_counter()
        reward = search.incumbent.reward_units if search.incumbent else None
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
