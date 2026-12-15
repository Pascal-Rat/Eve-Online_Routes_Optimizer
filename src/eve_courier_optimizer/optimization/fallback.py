"""Full CP-SAT event model for portable installs and unsupported native problems."""

from dataclasses import dataclass

from ortools.sat.python import cp_model

from eve_courier_optimizer.optimization.models import pickup_delivery
from eve_courier_optimizer.optimization.models.reward import (
    RewardBoundRecorder,
    integer_upper_bound,
)
from eve_courier_optimizer.optimization.models.selection_bounds import SelectionCuts
from eve_courier_optimizer.optimization.proof_certificate import SearchEvidence
from eve_courier_optimizer.optimization.solver_config import SearchBudget, SolverConfig
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import VerifiedRoute


@dataclass(frozen=True, slots=True)
class EventSearch:
    problem: RouteProblem
    graph: UniverseGraph
    config: SolverConfig

    def solve(self, search: SearchEvidence, budget: SearchBudget, cuts: SelectionCuts) -> None:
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

    def shorten(self, search: SearchEvidence, phase: SearchBudget) -> None:
        assert search.incumbent is not None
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
