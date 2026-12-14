def solve(
    distances: list[list[int]],
    jobs: list[tuple[int, int, int, int, int]],
    horizon: int,
    jump: int,
    service: int,
    cargo: int,
    funds: int,
    parcels: int,
    seconds: float,
) -> tuple[bool, int, list[int], int]: ...
