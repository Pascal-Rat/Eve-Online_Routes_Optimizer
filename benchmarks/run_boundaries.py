"""Check that changes in search representation preserve the known optimum."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from time import perf_counter

from benchmarks.run_stress import prepare_case
from eve_courier_optimizer._native import ExactStrategy, IndexedRouteProblem
from eve_courier_optimizer.domain import ContractSnapshot, PublicCourierContract
from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import SolarSystem, UniverseGraph


def check_impossible_listing() -> None:
    graph, base = prepare_case("clustered_rolling")
    # Two new ports on a dead end. Delivery takes 394 seconds, but getting
    # home needs another 390, exceeding the entire 600-second session.
    spur = range(26, 57)
    graph = UniverseGraph(
        systems={**graph.systems, **{i: SolarSystem(i, 10, str(i), 0.9) for i in spur}},
        adjacency={
            **graph.adjacency,
            25: (*graph.adjacency[25], 26),
            **{i: (i - 1, i + 1) if i < 56 else (55,) for i in spur},
        },
        station_systems={**graph.station_systems, **{100 + i: i for i in spur}},
        regions=graph.regions,
        metadata=graph.metadata,
    )
    now = base.constraints.snapshot_time
    extra = PublicCourierContract(
        contract_id=100,
        origin_location_id=126,
        destination_location_id=156,
        volume_units=10,
        collateral_units=10,
        reward_units=1,
        date_expired=now + timedelta(days=1),
        days_to_complete=1,
    )
    snapshot = ContractSnapshot(now, "2026-08-05", 1, (10,), (*base.contracts, extra))
    filtered = RouteProblem.from_snapshot(snapshot, graph, base.constraints)
    if replace(filtered, scope=base.scope) != base or not filtered.scope.is_untruncated:
        raise AssertionError("an impossible listing changed the effective problem")
    config = SolverConfig(
        max_time_seconds=10, random_seed=17, num_workers=4, minimize_finish_time_after_proof=False
    )
    for problem in (base, filtered):
        optimizer = RouteOptimizer(problem, graph, config=config)
        result = optimizer.solve()
        cert = result.certificate
        if not (
            cert.feasibility_verified
            and result.total_reward_units == cert.best_bound_units == 25330
        ):
            raise AssertionError("lost the clustered optimum")
        method = next(step.detail for step in optimizer.steps if step.phase == "exact")
        print(
            f"{problem.scope.public_couriers_seen} listings  {cert.wall_time_seconds:7.3f}s  "
            f"{method}  reward {result.total_reward_units}"
        )


def unit_trips(
    systems: int,
    legs: int,
    jobs: list[tuple[int, int]],
    *,
    mandatory: bool = False,
    reward: int = 1,
) -> IndexedRouteProblem:
    capacity = 1 if mandatory else len(jobs)
    return IndexedRouteProblem(
        jump_distances=[[int(i != j) for j in range(systems)] for i in range(systems)],
        tasks=[(u, v, 1, 1, reward, legs, legs, int(mandatory)) for u, v in jobs],
        finish_system=0,
        horizon_seconds=legs,
        seconds_per_jump=1,
        service_seconds=0,
        parcel_limit=capacity,
        cargo_capacity=capacity,
        collateral_budget=len(jobs),
        rolling_collateral=True,
    )


def measure(
    label: str,
    problem: IndexedRouteProblem,
    floor: int,
    optimum: int,
    expected: ExactStrategy,
    reason: str = "",
) -> None:
    start = perf_counter()
    exact = problem.maximize_reward(floor, 5)
    elapsed = perf_counter() - start
    result = exact.search
    if (
        not result.complete
        or result.reward != optimum
        or result.route is None
        or exact.strategy != expected
        or exact.fallback_reason != reason
    ):
        raise AssertionError(
            f"{label} returned {result.reward} via {exact.strategy} {exact.fallback_reason}"
            f", complete={result.complete}"
        )
    print(
        f"{label:<19} {1000 * elapsed:8.2f}ms  {result.explored_states:8} states  "
        f"{exact.strategy.name} {exact.fallback_reason}"
    )


def check_exact_search() -> None:
    for size in (28, 29):
        problem = unit_trips(2, 2 * size, [(0, 1)] * size, mandatory=True)
        measure(
            f"cache / {size} jobs",
            problem,
            -1,
            size,
            ExactStrategy.CONTRACT_SELECTION,
            "no incumbent",
        )
    for ports in (10, 11, 22):
        problem = unit_trips(ports, 4, [(0, i) for i in range(1, ports)] * 3)
        measure(f"{ports} ports", problem, 5, 9, ExactStrategy.SYSTEM_VISITS)
    for size, legs, method, reason in (
        (64, 31, ExactStrategy.SYSTEM_VISITS, ""),
        (65, 31, ExactStrategy.CONTRACT_SELECTION, "task mask"),
        (64, 32, ExactStrategy.CONTRACT_SELECTION, "leg count"),
    ):
        measure(
            f"{size} jobs / {legs} legs",
            unit_trips(2, legs, [(0, 1)] * size),
            size - 1,
            size,
            method,
            reason,
        )
    # The complete graph exceeds the path index allowance. An ordered ring
    # of jobs still admits a short witness through the general fallback.
    ring = [(i, (i + 1) % 12) for i in range(12)] + [(11, 0)]
    measure(
        "path index budget",
        unit_trips(12, 12, ring),
        12,
        13,
        ExactStrategy.CONTRACT_SELECTION,
        "path index budget",
    )


def check_trip_flow() -> None:
    for ports, jobs, reward, expected in (
        (256, 1, 1, None),
        (257, 1, 1, "system limit"),
        (2, 1024, 1, None),
        (2, 1025, 1, "task limit"),
        (2, 1, 2**53 - 1, None),
        (2, 1, 2**53, "objective precision"),
    ):
        start = perf_counter()
        problem = unit_trips(ports, 2, [(0, 1)] * jobs, reward=reward)
        reason = problem.trip_flow_skip_reason
        if reason != expected:
            raise AssertionError(f"unexpected trip flow decision {reason!r}")
        print(
            f"trip flow {ports:3} ports {jobs:4} jobs  "
            f"{1000 * (perf_counter() - start):7.2f}ms  {reason or 'eligible'}"
        )


if __name__ == "__main__":
    check_exact_search()
    check_trip_flow()
    check_impossible_listing()
