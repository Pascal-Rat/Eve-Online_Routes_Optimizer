"""One verified route, one decreasing reward ceiling and one shared deadline."""

from __future__ import annotations

import time
from collections.abc import Callable

from eve_courier_optimizer.domain import CollateralMode, SolveResult
from eve_courier_optimizer.optimization.proof_certificate import SearchEvidence, certify
from eve_courier_optimizer.optimization.search import SearchResult
from eve_courier_optimizer.optimization.search.native import NativeSearch
from eve_courier_optimizer.optimization.solver_config import SearchBudget, SolverConfig
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.exhaustive_optimum import solve_exhaustively
from eve_courier_optimizer.verification.route_replay import VerifiedRoute

# Reserve time for bounding and repair when the exact search is expensive.
INITIAL_SEARCH_SECONDS = 2.0
PROPOSAL_SECONDS = 0.05
REPAIR_SECONDS = 2.0
MIN_JOBS_FOR_SYSTEM_TOUR = 20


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

    def solve(self) -> SolveResult:
        started = time.perf_counter()
        budget = SearchBudget(self.config.max_time_seconds)
        if self.progress:
            self.progress("Building a feasible route")
        p = self.problem
        if self._impossible_start():
            return certify(
                p, SearchEvidence(None, None, "NATIVE_INFEASIBLE", proven_infeasible=True)
            )
        native = NativeSearch.prepare(p, self.graph)
        seed = native.construct(deadline=budget.deadline)
        total = p.committed_reward_units + sum(j.reward_units for j in p.contracts)
        search = SearchEvidence(seed, total, "TIME_LIMIT")
        if search.reward_proven:
            search.solver_status = "TRIVIAL_BOUND_MATCHED"
        elif not budget.expired():
            self._maximize(search, budget, native)

        if search.reward_proven and not budget.expired():
            if self.config.minimize_finish_time_after_proof:
                self._shorten(search, budget, native)
            self._check_reference(search, budget)
        search.wall_time_seconds = time.perf_counter() - started
        return certify(p, search)

    def _impossible_start(self) -> bool:
        p = self.problem
        c = p.constraints
        return (
            p.initial_cargo_units > c.cargo_capacity_units
            or p.initial_collateral_units > c.collateral_budget_units
            or (
                c.max_simultaneous_contracts is not None
                and p.initial_parcel_count > c.max_simultaneous_contracts
            )
            or any(
                (c.start_system_id, system) not in p.jump_matrix
                for system in c.mandatory_system_ids(p.active_shipments)
            )
        )

    def _maximize(self, search: SearchEvidence, budget: SearchBudget, native: NativeSearch) -> None:
        started = time.perf_counter()
        self._native_search(search, budget, native)
        search.compact_seconds = time.perf_counter() - started
        if search.finished or budget.expired():
            return
        if len(self.problem.contracts) >= MIN_JOBS_FOR_SYSTEM_TOUR:
            self._bound_and_repair(search, budget, native)
            if search.finished or budget.expired():
                return

        # A stronger floor can prune most of the remaining combinations. With no
        # seed the same search first tries to schedule every mandatory action.
        if search.incumbent is None or native.fits_task_mask(search.incumbent):
            result = native.exact(search.incumbent, budget.remaining())
            search.compact_seconds += result.wall_time_seconds
            self._accept(search, result)

    def _native_search(
        self, search: SearchEvidence, budget: SearchBudget, native: NativeSearch
    ) -> None:
        seconds = min(INITIAL_SEARCH_SECONDS, budget.remaining() / 4)
        batches = native.batches(search.incumbent, seconds)
        if batches is not None:
            self._accept(search, batches, "NATIVE_BATCH")
            return

        bound = native.collateral_bound(budget.remaining(PROPOSAL_SECONDS))
        if bound is not None:
            ceiling, proposal = bound
            search.tighten(ceiling)
            if not search.reward_proven and not budget.expired():
                search.incumbent = native.repair(
                    search.incumbent,
                    proposal,
                    ceiling=ceiling,
                    seed=self.config.random_seed,
                    deadline=min(budget.deadline, time.perf_counter() + PROPOSAL_SECONDS),
                )
            if search.reward_proven:
                search.solver_status = "NATIVE_COLLATERAL_OPTIMAL"
                return

        # If a dense pool exceeds the mask and jobs share stops, first seek a
        # better floor via the system tour. The exact pass follows repair.
        if search.incumbent and native.prefers_system_tour(search.incumbent):
            return
        if not budget.expired():
            self._accept(search, native.exact(search.incumbent, min(seconds, budget.remaining())))

    def _accept(self, search: SearchEvidence, result: SearchResult, method: str = "NATIVE") -> None:
        if result.complete and result.upper_bound_units is None:
            search.proven_infeasible = True
            search.upper_bound_units = None
            search.solver_status = method + "_INFEASIBLE"
            return
        if result.objective_units is not None:
            witness = VerifiedRoute.verify(
                self.problem, self.graph, result.visits, result.selected_contract_ids
            )
            if witness.quality[0] != result.objective_units:
                raise RuntimeError("native search disagrees with route replay")
            search.consider(witness)
        search.tighten(result.upper_bound_units)
        if search.reward_proven:
            search.solver_status = method + "_OPTIMAL"
        elif search.master is None:
            search.solver_status = "NATIVE_LIMIT"

    def _bound_and_repair(
        self, search: SearchEvidence, budget: SearchBudget, native: NativeSearch
    ) -> None:
        if self.progress:
            self.progress("Bounding reward and trying the proposed contracts")
        proposal: tuple[int, ...] = ()
        if self.config.relaxation_time_seconds:
            result = native.system_bound(
                search.incumbent,
                deadline=budget.deadline,
                limit=self.config.relaxation_time_seconds,
                seed=self.config.random_seed,
                workers=self.config.num_workers,
                log=self.config.log_search_progress,
            )
            search.master = result
            if result.status_name == "INFEASIBLE":
                search.proven_infeasible = True
                search.upper_bound_units = None
                search.solver_status = "MASTER_INFEASIBLE"
                return
            search.tighten(result.upper_bound_units)
            search.solver_status = "MASTER_BOUND"
            proposal = tuple(native.contracts[i] for i in result.proposal)
        if not search.reward_proven and not budget.expired():
            assert search.upper_bound_units is not None
            search.incumbent = native.repair(
                search.incumbent,
                proposal,
                ceiling=search.upper_bound_units,
                seed=self.config.random_seed,
                deadline=time.perf_counter() + min(REPAIR_SECONDS, budget.remaining() / 2),
            )
        if search.reward_proven:
            search.solver_status = (
                "MASTER_BOUND_MATCHED" if search.master else "TRIVIAL_BOUND_MATCHED"
            )

    def _shorten(self, search: SearchEvidence, budget: SearchBudget, native: NativeSearch) -> None:
        """Only reorder the winning contracts. Duration never changes the reward proof."""
        assert search.incumbent is not None
        if native.fits_task_mask(search.incumbent):
            if self.progress:
                self.progress("Reward proven. Checking for a shorter route")
            shorter, _ = native.shorten(
                search.incumbent, budget.remaining(self.config.secondary_time_seconds)
            )
            search.consider(shorter)

    def _check_reference(self, result: SearchEvidence, budget: SearchBudget) -> None:
        if (
            result.reward_proven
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
            if reference.complete and reference.objective_units != result.upper_bound_units:
                raise RuntimeError(
                    "Reward optimum disagrees with independent exhaustive reference solver: "
                    f"{result.upper_bound_units} != {reference.objective_units}"
                )
            result.reference_verified = reference.complete
