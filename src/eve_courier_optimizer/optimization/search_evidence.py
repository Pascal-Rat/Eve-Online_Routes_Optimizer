"""Problem-scoped evidence exchanged by native search, replay and certification."""

from dataclasses import dataclass
from enum import Enum, StrEnum, auto

from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.verification.route_replay import VerifiedRoute


class TripFlowStatus(StrEnum):
    UNKNOWN = "UNKNOWN"
    OPTIMAL = "OPTIMAL"
    FEASIBLE = "FEASIBLE"
    INFEASIBLE = "INFEASIBLE"


class NativeOutcome(Enum):
    """An exhaustive search can certify an existing route without returning a new one."""

    INTERRUPTED = auto()
    OPTIMAL = auto()
    INFEASIBLE = auto()


class SearchMethod(Enum):
    TOTAL_REWARD = auto()
    COLLATERAL = auto()
    RESOURCE = auto()
    SINGLE_LANE_PACKING = auto()
    EXACT = auto()
    TRIP_FLOW = auto()


@dataclass(frozen=True, slots=True)
class TripFlowResult:
    problem: RouteProblem
    status: TripFlowStatus
    upper_bound_units: int | None
    proposed_contract_ids: tuple[int, ...]
    wall_time_seconds: float
    branches: int
    conflicts: int
    routed_systems: int
    pairs: int
    cliques: int


@dataclass(frozen=True, slots=True)
class RewardSearchResult:
    """An improved route and a proven ceiling can arrive independently."""

    problem: RouteProblem
    outcome: NativeOutcome
    candidate: VerifiedRoute | None = None
    upper_bound_units: int | None = None
    explored_states: int = 0
    strategy: str = ""
    method: SearchMethod = SearchMethod.EXACT

    def __post_init__(self) -> None:
        if self.candidate is not None:
            self.candidate.require_problem(self.problem)
        if self.outcome is NativeOutcome.INFEASIBLE and self.candidate is not None:
            raise ValueError("infeasible search returned a route")
        if (self.outcome is NativeOutcome.OPTIMAL) != (self.upper_bound_units is not None):
            raise ValueError("only a completed feasible search certifies a reward ceiling")


@dataclass(frozen=True, slots=True)
class CollateralBound:
    problem: RouteProblem
    upper_bound_units: int
    proposed_contract_ids: tuple[int, ...]
