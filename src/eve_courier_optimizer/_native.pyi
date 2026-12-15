from collections.abc import Mapping, Sequence

ortools_version: str

class Gates:
    def __init__(self, graph: Mapping[int, Sequence[int]], /) -> None: ...
    def distances(self, source: int, targets: list[int], /) -> dict[int, int]: ...
    def path(self, source: int, destination: int, /) -> list[int] | None: ...
    def reachable(self, source: int, radius: int, /) -> list[int]: ...

class Problem:
    def __init__(
        self,
        *,
        distance: list[list[int]],
        jobs: Sequence[tuple[int, int, int, int, int, int, int, int]],
        finish: int,
        horizon: int,
        jump: int,
        service: int,
        parcels: int,
        cargo: int,
        collateral: int,
        rolling: bool,
    ) -> None: ...
    def collateral_bound(self, seconds: float, /) -> tuple[int, list[int]] | None: ...
    def batches(
        self, floor: int, seconds: float, /
    ) -> tuple[bool, int, list[int] | None, int] | None: ...
    def exact(
        self, floor: int, seconds: float, /
    ) -> tuple[tuple[bool, int, list[int] | None, int], list[list[int]]]: ...
    def shorten(
        self, selected: list[int], jumps: int, seconds: float, /
    ) -> tuple[bool, list[int] | None]: ...
    def construct(self, ranked: list[int], seconds: float, /) -> list[int] | None: ...
    def repair(
        self, route: list[int], proposal: list[int], ceiling: int, seed: int, seconds: float, /
    ) -> list[int] | None: ...
