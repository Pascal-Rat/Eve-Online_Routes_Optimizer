"""One verified route, one decreasing reward ceiling and one shared deadline."""

from __future__ import annotations

import time
from collections.abc import Callable

from eve_courier_optimizer.domain import CollateralMode, SolveResult
from eve_courier_optimizer.optimization.models import selection_bounds
from eve_courier_optimizer.optimization.models.selection_bounds import SelectionCuts
from eve_courier_optimizer.optimization.proof_certificate import SearchEvidence, certify
from eve_courier_optimizer.optimization.search import SearchResult
from eve_courier_optimizer.optimization.search.native import NativeSearch
from eve_courier_optimizer.optimization.search.route_insertion import RouteBuilder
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
        builder = RouteBuilder(p, self.graph)
        seed = builder.construct(deadline=budget.deadline)
        total = p.committed_reward_units + sum(j.reward_units for j in p.contracts)
        search = SearchEvidence(seed, total, "TIME_LIMIT")
        if search.reward_proven:
            search.solver_status = "TRIVIAL_BOUND_MATCHED"
        elif not budget.expired():
            self._maximize(search, budget, builder)

        if search.reward_proven and not budget.expired():
            if self.config.minimize_finish_time_after_proof:
                self._shorten(search, budget, builder.native)
            self._check_reference(search, budget)
        search.wall_time_seconds = time.perf_counter() - started
        return certify(p, search)

    def _maximize(
        self, search: SearchEvidence, budget: SearchBudget, builder: RouteBuilder
    ) -> None:
        native = builder.native
        if native is not None:
            started = time.perf_counter()
            self._native_search(search, budget, native)
            search.compact_seconds = time.perf_counter() - started
            if search.finished or budget.expired():
                return

        cuts = SelectionCuts((), ())
        if len(self.problem.contracts) >= MIN_JOBS_FOR_SYSTEM_TOUR:
            cuts = self._bound_and_repair(search, budget, builder)
            if search.finished or budget.expired():
                return

        if native is None or search.incumbent is None:
            # A missing seed can mean tight mandatory deadlines. Only a proof can
            # rule them out. Keep the general model available for these cases.
            from eve_courier_optimizer.optimization.fallback import EventSearch

            if self.progress:
                self.progress("Searching all pickup and delivery orders")
            if not budget.expired():
                EventSearch(self.problem, self.graph, self.config).solve(search, budget, cuts)
            return

        # A stronger floor can prune most of the remaining combinations. Do not
        # repeat the search if the required tasks cannot fit the native masks.
        if native.fits_task_mask(search.incumbent):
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
        self, search: SearchEvidence, budget: SearchBudget, builder: RouteBuilder
    ) -> SelectionCuts:
        if self.progress:
            self.progress("Bounding reward and trying the proposed contracts")
        proposal: tuple[int, ...] = ()
        cuts = SelectionCuts((), ())
        if self.config.relaxation_time_seconds:
            from eve_courier_optimizer.optimization.models.system_tour import SystemTourModel

            if budget.expired():
                return cuts
            cuts = selection_bounds.build_selection_cuts(self.problem)
            search.pairs, search.cliques = len(cuts.pairs), len(cuts.cliques)
            master = SystemTourModel(self.problem, selection_cuts=cuts)
            if search.incumbent:
                master.install_incumbent(search.incumbent)
            seconds = min(self.config.relaxation_time_seconds, budget.remaining() / 2)
            if seconds <= 0:
                return cuts
            result = master.solve(max_time_seconds=seconds, random_seed=self.config.random_seed)
            search.master = result
            if result.status_name == "INFEASIBLE":
                search.proven_infeasible = True
                search.upper_bound_units = None
                search.solver_status = "MASTER_INFEASIBLE"
                return cuts
            search.tighten(result.upper_bound_units)
            search.solver_status = "MASTER_BOUND"
            proposal = result.selected_contract_ids
        if not search.reward_proven and not budget.expired():
            assert search.upper_bound_units is not None
            search.incumbent = builder.repair(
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
        return cuts

    def _shorten(
        self, search: SearchEvidence, budget: SearchBudget, native: NativeSearch | None
    ) -> None:
        """Only reorder the winning contracts. Duration never changes the reward proof."""
        assert search.incumbent is not None
        if self.progress:
            self.progress("Reward proven. Checking for a shorter route")
        phase = SearchBudget(budget.remaining(self.config.secondary_time_seconds))
        if native is not None and native.fits_task_mask(search.incumbent):
            shorter, _ = native.shorten(search.incumbent, phase.remaining())
            search.consider(shorter)
        else:
            from eve_courier_optimizer.optimization.fallback import EventSearch

            if not phase.expired():
                EventSearch(self.problem, self.graph, self.config).shorten(search, phase)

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
