"""Problem-scoped evidence exchanged by native search, replay and certification."""

from dataclasses import dataclass
from enum import Enum, StrEnum, auto

from eve_courier_optimizer.domain import PlannedVisit
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.verification.route_replay import VerifiedRoute


class TripFlowStatus(StrEnum):
    UNKNOWN = "UNKNOWN"
    OPTIMAL = "OPTIMAL"
    FEASIBLE = "FEASIBLE"
    INFEASIBLE = "INFEASIBLE"


class SearchMethod(Enum):
    TOTAL_REWARD = auto()
    COLLATERAL = auto()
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
    candidate: VerifiedRoute | None
    upper_bound_units: int | None
    complete: bool
    explored_states: int
    wall_time_seconds: float
    strategy: str = ""
    method: SearchMethod = SearchMethod.EXACT

    @property
    def objective_units(self) -> int | None:
        return self.candidate.reward_units if self.candidate else None

    @property
    def visits(self) -> tuple[PlannedVisit, ...]:
        return self.candidate.simulation.visits if self.candidate else ()

    @property
    def selected_contract_ids(self) -> tuple[int, ...]:
        return self.candidate.selected_contract_ids if self.candidate else ()


@dataclass(frozen=True, slots=True)
class CollateralBound:
    problem: RouteProblem
    upper_bound_units: int
    proposed_contract_ids: tuple[int, ...]
