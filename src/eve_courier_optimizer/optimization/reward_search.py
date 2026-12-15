"""One problem, its best replayed route and the tightest known reward ceiling."""

from __future__ import annotations

from eve_courier_optimizer.domain import SolverStatus
from eve_courier_optimizer.optimization.search_evidence import (
    CollateralBound,
    RewardSearchResult,
    SearchMethod,
    TripFlowResult,
    TripFlowStatus,
)
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.verification.exhaustive_optimum import ExhaustiveOptimum
from eve_courier_optimizer.verification.route_replay import VerifiedRoute


class RewardSearchState:
    """Only consistent evidence may replace a route or tighten its ceiling."""

    def __init__(self, problem: RouteProblem, initial: VerifiedRoute | None = None) -> None:
        self._problem = problem
        self._incumbent: VerifiedRoute | None = None
        self._upper_bound: int | None = problem.committed_reward_units + sum(
            job.reward_units for job in problem.contracts
        )
        self._method = SearchMethod.TOTAL_REWARD
        self._trip_flow: TripFlowResult | None = None
        self._reference_verified = False
        if problem.impossible_start:
            self._accept_infeasibility(SearchMethod.EXACT)
        if initial is not None:
            self.consider_route(initial)

    @property
    def problem(self) -> RouteProblem:
        return self._problem

    @property
    def incumbent(self) -> VerifiedRoute | None:
        return self._incumbent

    @property
    def upper_bound_units(self) -> int | None:
        return self._upper_bound

    @property
    def method(self) -> SearchMethod:
        return self._method

    @property
    def trip_flow_bound(self) -> TripFlowResult | None:
        return self._trip_flow

    @property
    def reference_verified(self) -> bool:
        return self._reference_verified

    @property
    def proven_infeasible(self) -> bool:
        # The total reward ceiling exists until infeasibility is proven.
        return self._upper_bound is None

    @property
    def reward_proven(self) -> bool:
        return self.incumbent is not None and self.incumbent.reward_units == self._upper_bound

    @property
    def finished(self) -> bool:
        return self.proven_infeasible or self.reward_proven

    @property
    def solver_status(self) -> SolverStatus:
        if self.method is SearchMethod.TRIP_FLOW:
            if self.proven_infeasible:
                return SolverStatus.TRIP_FLOW_INFEASIBLE
            return (
                SolverStatus.TRIP_FLOW_BOUND_MATCHED
                if self.reward_proven
                else SolverStatus.TRIP_FLOW_BOUND
            )
        if self.proven_infeasible:
            return (
                SolverStatus.SINGLE_LANE_PACKING_INFEASIBLE
                if self.method is SearchMethod.SINGLE_LANE_PACKING
                else SolverStatus.NATIVE_INFEASIBLE
            )
        if not self.reward_proven:
            return (
                SolverStatus.NATIVE_LIMIT
                if self.method in (SearchMethod.EXACT, SearchMethod.SINGLE_LANE_PACKING)
                else SolverStatus.TIME_LIMIT
            )
        return {
            SearchMethod.TOTAL_REWARD: SolverStatus.TRIVIAL_BOUND_MATCHED,
            SearchMethod.COLLATERAL: SolverStatus.NATIVE_COLLATERAL_OPTIMAL,
            SearchMethod.SINGLE_LANE_PACKING: SolverStatus.SINGLE_LANE_PACKING_OPTIMAL,
            SearchMethod.EXACT: SolverStatus.NATIVE_OPTIMAL,
        }[self.method]

    def _require_origin(self, problem: RouteProblem) -> None:
        if problem != self.problem:
            raise ValueError("solver evidence belongs to a different route problem")

    def _accept_infeasibility(self, method: SearchMethod) -> None:
        if self.incumbent:
            raise RuntimeError("infeasibility contradicts a verified incumbent")
        self._upper_bound = None
        self._method = method

    def _update(
        self, method: SearchMethod, bound: int | None, candidate: VerifiedRoute | None = None
    ) -> None:
        if self._upper_bound is None:
            raise RuntimeError("cannot update an infeasible search")
        ceiling = self._upper_bound if bound is None else min(bound, self._upper_bound)
        best = self.incumbent
        if candidate is not None:
            candidate.require_problem(self.problem)
            if best is None or candidate.quality > best.quality:
                best = candidate
        if ceiling < 0 or (best and best.reward_units > ceiling):
            raise RuntimeError("reward bound contradicts a verified incumbent")
        self._incumbent = best
        self._upper_bound = ceiling
        self._method = method

    def consider_route(self, candidate: VerifiedRoute) -> None:
        self._update(self.method, None, candidate)

    def apply_collateral(self, result: CollateralBound) -> None:
        self._require_origin(result.problem)
        self._update(SearchMethod.COLLATERAL, result.upper_bound_units)

    def apply_native(self, result: RewardSearchResult) -> None:
        self._require_origin(result.problem)
        method = result.method
        if result.complete and result.upper_bound_units is None:
            if result.objective_units is not None:
                raise RuntimeError("infeasible search returned a route")
            self._accept_infeasibility(method)
            return
        self._update(method, result.upper_bound_units, result.candidate)

    def apply_trip_flow(self, result: TripFlowResult) -> None:
        self._require_origin(result.problem)
        if result.status is TripFlowStatus.INFEASIBLE:
            self._accept_infeasibility(SearchMethod.TRIP_FLOW)
        elif result.upper_bound_units is not None:
            self._update(SearchMethod.TRIP_FLOW, result.upper_bound_units)
        self._trip_flow = result

    def check_reference(self, reference: ExhaustiveOptimum) -> None:
        self._require_origin(reference.problem)
        if not reference.complete:
            return
        objective = reference.objective_units
        if not self.reward_proven or objective != self._upper_bound:
            raise RuntimeError(
                "Reward optimum disagrees with independent exhaustive reference solver: "
                f"{self._upper_bound} != {objective}"
            )
        self._reference_verified = True
