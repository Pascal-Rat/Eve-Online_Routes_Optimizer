from eve_courier_optimizer._native import IndexedRouteProblem

version: str

class TripFlowBound:
    status_name: str
    upper_bound_units: int | None
    proposed_task_indices: list[int]
    wall_time_seconds: float
    branches: int
    conflicts: int
    routed_systems: int
    pairs: int
    cliques: int

def compute_trip_flow_bound(
    problem: IndexedRouteProblem,
    incumbent: list[int] | None,
    seconds: float,
    seed: int,
    workers: int,
    log: bool,
    infeasible_selections: list[list[int]],
    /,
) -> TripFlowBound: ...
