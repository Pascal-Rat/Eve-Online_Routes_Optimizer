from collections.abc import Mapping, Sequence

ortools_version: str

class StargateGraph:
    def __init__(self, graph: Mapping[int, Sequence[int]], /) -> None: ...
    def jump_distances(
        self, source: int, targets: list[int], /, *, reverse: bool = False
    ) -> dict[int, int]: ...
    def shortest_path(self, source: int, destination: int, /) -> list[int] | None: ...
    def reachable_systems(self, source: int, radius: int, /) -> list[int]: ...

class IndexedRouteProblem:
    def __init__(
        self,
        *,
        jump_distances: list[list[int]],
        tasks: Sequence[tuple[int, int, int, int, int, int, int, int]],
        finish_system: int,
        horizon_seconds: int,
        seconds_per_jump: int,
        service_seconds: int,
        parcel_limit: int,
        cargo_capacity: int,
        collateral_budget: int,
        rolling_collateral: bool,
    ) -> None: ...
    @property
    def trip_flow_skip_reason(self) -> str: ...
    def compute_collateral_bound(self, seconds: float, /) -> tuple[int, list[int]] | None: ...
    def solve_single_lane(
        self, reward_floor: int, seconds: float, /
    ) -> tuple[bool, int, list[int] | None, int] | None: ...
    def maximize_reward(
        self, reward_floor: int, seconds: float, workers: int = 1, /
    ) -> tuple[tuple[bool, int, list[int] | None, int], list[list[int]], str]: ...
    def minimize_manifest_jumps(
        self, selected: list[int], jumps: int, seconds: float, /
    ) -> tuple[bool, list[int] | None]: ...
    def build_initial_route(self, ranked: list[int], seconds: float, /) -> list[int] | None: ...
    def improve_route(
        self,
        route: list[int],
        proposed_task_indices: list[int],
        ceiling: int,
        seed: int,
        seconds: float,
        /,
    ) -> list[int] | None: ...
