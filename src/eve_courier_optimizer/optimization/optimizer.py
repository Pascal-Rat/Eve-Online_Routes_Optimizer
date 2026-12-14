"""One verified route, one decreasing reward ceiling and one shared deadline."""

from __future__ import annotations

import time
from collections.abc import Callable

from ortools.sat.python import cp_model

from eve_courier_optimizer.domain import CollateralMode, SolveResult
from eve_courier_optimizer.optimization.models import pickup_delivery, selection_bounds, system_tour
from eve_courier_optimizer.optimization.models.reward import (
    RewardBoundRecorder,
    integer_upper_bound,
)
from eve_courier_optimizer.optimization.models.selection_bounds import SelectionCuts
from eve_courier_optimizer.optimization.proof_certificate import SearchEvidence, certify
from eve_courier_optimizer.optimization.search import haul_batches, route_insertion
from eve_courier_optimizer.optimization.solver_config import SearchBudget, SolverConfig
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.exhaustive_optimum import solve_exhaustively
from eve_courier_optimizer.verification.route_replay import VerifiedRoute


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
        builder = route_insertion.RouteBuilder(p, self.graph)
        seed = builder.construct(deadline=budget.deadline)
        total = p.committed_reward_units + sum(j.reward_units for j in p.contracts)
        search = SearchEvidence(seed, total, "TIME_LIMIT")
        cuts = SelectionCuts((), ())
        if search.reward_proven:
            search.solver_status = "TRIVIAL_BOUND_MATCHED"
        elif not budget.expired():
            self._compact_search(search, budget, builder)
            if (
                len(p.contracts) >= 20
                and not search.reward_proven
                and not search.proven_infeasible
                and not budget.expired()
            ):
                cuts = selection_bounds.build_selection_cuts(p)
                search.pairs, search.cliques = len(cuts.pairs), len(cuts.cliques)
                self._bound_and_repair(search, budget, cuts, builder)

        if not search.reward_proven and not search.proven_infeasible and not budget.expired():
            self._search_events(search, budget, cuts)
        if search.reward_proven and not budget.expired():
            if self.config.minimize_finish_time_after_proof:
                self._shorten(search, budget, builder)
            self._check_reference(search, budget)
        search.wall_time_seconds = time.perf_counter() - started
        return certify(p, search)

    def _compact_search(
        self, search: SearchEvidence, budget: SearchBudget, builder: route_insertion.RouteBuilder
    ) -> None:
        """Try at most one exact specialization before constructing either large model."""
        seconds = min(2.0, budget.remaining() / 4)
        if seconds <= 0:
            return
        p = self.problem
        result = None
        method = "BATCH"
        if len(p.contracts) >= 20:
            result = haul_batches.solve_batches(
                p, max_time_seconds=seconds, random_seed=self.config.random_seed
            )
        if result is None:
            if builder.native is None:
                return
            # A large number of parcels sharing very few stops favors the system tour.
            jobs = len(search.incumbent.selected_contract_ids) if search.incumbent else 0
            if len(p.endpoint_system_ids) <= jobs and len(p.contracts) >= 20:
                if len(p.contracts) > 28 or jobs >= 16:
                    return
                seconds = min(seconds, 0.2)
            result = builder.native.exact(search.incumbent, seconds)
            method = "NATIVE"
            if result.complete and result.upper_bound_units is None:
                search.proven_infeasible = True
                search.upper_bound_units = None
                search.solver_status = "NATIVE_INFEASIBLE"
        search.compact_seconds = result.wall_time_seconds
        search.branches += result.cp_branches
        search.conflicts += result.cp_conflicts
        if result.objective_units is not None:
            witness = VerifiedRoute.verify(
                self.problem, self.graph, result.visits, result.selected_contract_ids
            )
            if witness.quality[0] != result.objective_units:
                raise RuntimeError("compact search disagrees with route replay")
            search.consider(witness)
        search.tighten(result.upper_bound_units)
        if search.reward_proven:
            search.solver_status = method + "_OPTIMAL"

    def _bound_and_repair(
        self,
        search: SearchEvidence,
        budget: SearchBudget,
        cuts: SelectionCuts,
        builder: route_insertion.RouteBuilder,
    ) -> None:
        if self.progress:
            self.progress("Bounding reward and trying the proposed contracts")
        proposal: tuple[int, ...] = ()
        if self.config.relaxation_time_seconds and not budget.expired():
            master = system_tour.SystemTourModel(self.problem, selection_cuts=cuts)
            if search.incumbent:
                master.install_incumbent(search.incumbent)
            seconds = min(self.config.relaxation_time_seconds, budget.remaining() / 2)
            if seconds <= 0:
                return
            result = master.solve(max_time_seconds=seconds, random_seed=self.config.random_seed)
            search.master = result
            if result.status_name == "INFEASIBLE":
                search.proven_infeasible = True
                search.upper_bound_units = None
                search.solver_status = "MASTER_INFEASIBLE"
                return
            search.tighten(result.upper_bound_units)
            proposal = result.selected_contract_ids
        if not search.reward_proven and not budget.expired():
            assert search.upper_bound_units is not None
            search.incumbent = builder.repair(
                search.incumbent,
                proposal,
                ceiling=search.upper_bound_units,
                seed=self.config.random_seed,
                deadline=time.perf_counter() + min(2.0, budget.remaining() / 2),
            )
        if search.reward_proven:
            search.solver_status = (
                "MASTER_BOUND_MATCHED" if search.master else "TRIVIAL_BOUND_MATCHED"
            )

    def _search_events(
        self, search: SearchEvidence, budget: SearchBudget, cuts: SelectionCuts
    ) -> None:
        if self.progress:
            self.progress("Searching all pickup and delivery orders")
        route = pickup_delivery.PickupDeliveryModel(self.problem, selection_cuts=cuts)
        assert search.upper_bound_units is not None
        route.model.add(route.total_reward_units <= search.upper_bound_units)
        if search.incumbent:
            route.install_incumbent(search.incumbent)
        if error := route.model.validate():
            raise ValueError(f"invalid or numerically unsafe CP-SAT model: {error}")
        if budget.expired():
            return
        solver = self.config.solver(seconds=budget.remaining())
        bounds = RewardBoundRecorder()
        solver.best_bound_callback = bounds
        status = solver.solve(route.model)
        search.solver_status = solver.status_name(status)
        search.record(solver)
        if status == cp_model.MODEL_INVALID:
            raise ValueError("CP-SAT rejected the validated exact model")
        if status == cp_model.INFEASIBLE:
            search.proven_infeasible = True
            search.upper_bound_units = None
        elif status == cp_model.UNKNOWN:
            # Without a bound callback the solver's default zero has no meaning.
            search.tighten(bounds.upper_bound_units)
            if search.incumbent:
                search.solver_status += "_WITH_INCUMBENT"
        else:
            witness = VerifiedRoute.verify(self.problem, self.graph, *route.extract(solver))
            reward = int(solver.value(route.total_reward_units))
            if witness.quality[0] != reward:
                raise RuntimeError("independent simulation reward does not match solver objective")
            search.consider(witness)
            search.tighten(
                reward
                if status == cp_model.OPTIMAL
                else integer_upper_bound(solver.best_objective_bound)
            )

    def _shorten(
        self, search: SearchEvidence, budget: SearchBudget, builder: route_insertion.RouteBuilder
    ) -> None:
        """Only reorder the winning contracts. Duration never changes the reward proof."""
        assert search.incumbent is not None
        if self.progress:
            self.progress("Reward proven. Checking for a shorter route")
        phase = SearchBudget(budget.remaining(self.config.secondary_time_seconds))
        if builder.native is not None:
            shorter, complete = builder.native.shorten(search.incumbent, phase.remaining(0.25))
            search.consider(shorter)
            if complete or phase.expired():
                return
        reduced = self.problem.restrict_contracts(search.incumbent.selected_contract_ids)
        route = pickup_delivery.PickupDeliveryModel(reduced)
        for selected in route.contract_is_selected.values():
            route.model.add(selected == 1)
        route.model.minimize(route.finish_time_seconds)
        if phase.expired():
            return
        solver = self.config.solver(seconds=phase.remaining())
        status = solver.solve(route.model)
        search.record(solver)
        if status in (cp_model.INFEASIBLE, cp_model.MODEL_INVALID):
            raise RuntimeError("duration refinement rejected a verified route")
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            search.consider(VerifiedRoute.verify(self.problem, self.graph, *route.extract(solver)))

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
