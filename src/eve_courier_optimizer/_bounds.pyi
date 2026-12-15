from eve_courier_optimizer._native import Problem

version: str

class TourBound:
    status_name: str
    upper_bound_units: int | None
    proposal: list[int]
    wall_time_seconds: float
    branches: int
    conflicts: int
    routed_systems: int
    pairs: int
    cliques: int

def bound_tour(
    problem: Problem,
    incumbent: list[int] | None,
    seconds: float,
    seed: int,
    workers: int,
    log: bool,
    rejected: list[list[int]],
    /,
) -> TourBound: ...
