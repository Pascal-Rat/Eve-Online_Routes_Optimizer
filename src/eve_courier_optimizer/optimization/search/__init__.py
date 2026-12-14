"""Small exact solvers return a witness and a bound independently."""

from dataclasses import dataclass

from eve_courier_optimizer.domain import PlannedAction


@dataclass(frozen=True, slots=True)
class SearchResult:
    objective_units: int | None
    upper_bound_units: int | None
    visits: tuple[PlannedAction, ...]
    selected_contract_ids: tuple[int, ...]
    complete: bool
    explored_states: int
    wall_time_seconds: float
    cp_branches: int = 0
    cp_conflicts: int = 0
