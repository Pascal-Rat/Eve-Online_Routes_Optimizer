"""One problem, its best replayed route and the tightest known reward ceiling."""

from __future__ import annotations

from eve_courier_optimizer.domain import ProofStatus
from eve_courier_optimizer.optimization.resource_bound import resource_ceiling
from eve_courier_optimizer.optimization.search_evidence import (
    CollateralBound,
    NativeOutcome,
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
        self._status = ProofStatus.UNKNOWN
        self._ceiling = problem.committed_reward_units + sum(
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
        return None if self.proven_infeasible else self._ceiling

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
    def status(self) -> ProofStatus:
        return self._status

    @property
    def proven_infeasible(self) -> bool:
        return self.status is ProofStatus.PROVEN_INFEASIBLE

    @property
    def reward_proven(self) -> bool:
        return self.status is ProofStatus.PROVEN_OPTIMAL

    @property
    def finished(self) -> bool:
        return self.proven_infeasible or self.reward_proven

    def _require_origin(self, problem: RouteProblem) -> None:
        if problem != self.problem:
            raise ValueError("solver evidence belongs to a different route problem")

    def _accept_infeasibility(self, method: SearchMethod) -> None:
        if self.incumbent:
            raise RuntimeError("infeasibility contradicts a verified incumbent")
        self._status = ProofStatus.PROVEN_INFEASIBLE
        self._method = method

    def _update(
        self, method: SearchMethod, bound: int | None, candidate: VerifiedRoute | None = None
    ) -> None:
        if self.proven_infeasible:
            raise RuntimeError("cannot update an infeasible search")
        ceiling = self._ceiling if bound is None else min(bound, self._ceiling)
        best = self.incumbent
        if candidate is not None:
            candidate.require_problem(self.problem)
            if best is None or candidate.quality > best.quality:
                best = candidate
        if ceiling < 0 or (best and best.reward_units > ceiling):
            raise RuntimeError("reward bound contradicts a verified incumbent")
        if best is not None:
            self._status = (
                ProofStatus.PROVEN_OPTIMAL
                if best.reward_units == ceiling
                else ProofStatus.FEASIBLE_NOT_PROVEN
            )
        self._incumbent = best
        self._ceiling = ceiling
        self._method = method

    def consider_route(self, candidate: VerifiedRoute) -> None:
        self._update(self.method, None, candidate)

    def bound_remaining_reward(self) -> None:
        ceiling = resource_ceiling(self.problem)
        if ceiling < self._ceiling:
            self._update(SearchMethod.RESOURCE, ceiling)

    def apply_collateral(self, result: CollateralBound) -> None:
        self._require_origin(result.problem)
        self._update(SearchMethod.COLLATERAL, result.upper_bound_units)

    def apply_native(self, result: RewardSearchResult) -> None:
        self._require_origin(result.problem)
        if result.outcome is NativeOutcome.INFEASIBLE:
            self._accept_infeasibility(result.method)
            return
        if result.outcome is NativeOutcome.OPTIMAL:
            route = result.candidate or self.incumbent
            if route is None or route.reward_units != result.upper_bound_units:
                raise RuntimeError("native optimum requires a matching verified route")
        self._update(result.method, result.upper_bound_units, result.candidate)

    def apply_trip_flow(self, result: TripFlowResult) -> None:
        self._require_origin(result.problem)
        if result.status is TripFlowStatus.INFEASIBLE:
            self._accept_infeasibility(SearchMethod.TRIP_FLOW)
        elif result.upper_bound_units is not None and result.upper_bound_units <= self._ceiling:
            self._update(SearchMethod.TRIP_FLOW, result.upper_bound_units)
        self._trip_flow = result

    def check_reference(self, reference: ExhaustiveOptimum) -> None:
        self._require_origin(reference.problem)
        if not reference.complete:
            return
        objective = reference.objective_units
        if not self.reward_proven or objective != self._ceiling:
            raise RuntimeError(
                "Reward optimum disagrees with independent exhaustive reference solver: "
                f"{self._ceiling} != {objective}"
            )
        self._reference_verified = True
