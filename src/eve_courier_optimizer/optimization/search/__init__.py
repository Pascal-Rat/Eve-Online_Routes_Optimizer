"""Native searches return a witness and a bound independently."""

from dataclasses import dataclass

from eve_courier_optimizer.domain import PlannedVisit


@dataclass(frozen=True, slots=True)
class SearchResult:
    objective_units: int | None
    upper_bound_units: int | None
    visits: tuple[PlannedVisit, ...]
    selected_contract_ids: tuple[int, ...]
    complete: bool
    explored_states: int
    wall_time_seconds: float


@dataclass(frozen=True, slots=True)
class SearchStep:
    """Evidence after one phase of a solve, for developer benchmarks."""

    phase: str
    seconds: float
    reward: int | None
    ceiling: int | None
    states: int = 0
    exclusions: int = 0
