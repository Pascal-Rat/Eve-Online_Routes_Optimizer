"""Measure the effect of one planning rule at a time on verified, offline routes."""

from dataclasses import replace
from datetime import timedelta
from time import perf_counter

from benchmarks.run_empire import FIXTURE, PROFILES, benchmark_constraints, load_empire_graph
from benchmarks.run_frozen import frozen_inputs
from eve_courier_optimizer.domain import (
    CollateralMode,
    ContractSnapshot,
    PlanningConstraints,
    ProofStatus,
    SecurityPolicy,
    SystemKillActivity,
    ThreatCategory,
    TravelTimeModel,
)
from eve_courier_optimizer.eve.snapshot_file import read_snapshot
from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.security import observed_security_policy
from eve_courier_optimizer.routing.universe import UniverseGraph


def check(
    name: str,
    graph: UniverseGraph,
    snapshot: ContractSnapshot,
    constraints: PlanningConstraints,
    expected_isk: int,
    *,
    watch: frozenset[int] = frozenset(),
    expected_seconds: int | None = None,
) -> set[int]:
    started = perf_counter()
    problem = RouteProblem.from_snapshot(snapshot, graph, constraints)
    result = RouteOptimizer(
        problem, graph, config=SolverConfig(max_time_seconds=10, num_workers=4)
    ).solve()
    elapsed = perf_counter() - started
    cert = result.certificate
    if not (
        cert.feasibility_verified
        and cert.scope_untruncated
        and cert.status == ProofStatus.PROVEN_OPTIMAL
        and result.total_reward_units == cert.best_bound_units == expected_isk * 100
    ):
        raise AssertionError(f"{name} failed to prove {expected_isk} ISK")
    if expected_seconds is not None and result.finish_seconds != expected_seconds:
        raise AssertionError(f"{name} took {result.finish_seconds}s, expected {expected_seconds}s")
    visited = {system for leg in result.travel_legs for system in leg.jump_path}
    policy = constraints.security
    forbidden = (
        policy.threat_avoided_system_ids
        | policy.gank_avoided_system_ids
        | policy.avoided_system_ids
    )
    if visited & forbidden:
        raise AssertionError(f"{name} crossed blocked systems {visited & forbidden}")
    crossed = visited & watch
    names = ",".join(sorted(graph.systems[i].name for i in crossed)) or "-"
    print(
        name,
        len(problem.contracts),
        expected_isk,
        result.finish_seconds,
        f"{1000 * elapsed:.2f}",
        names,
    )
    return crossed


def check_empire() -> None:
    graph = load_empire_graph()
    snapshot = read_snapshot(FIXTURE)
    for profile in PROFILES:
        protected = benchmark_constraints(graph, snapshot, profile)
        watched = protected.security.threat_avoided_system_ids
        if len(watched) != 28:
            raise AssertionError("The frozen Empire policy must exclude 28 systems")
        control = replace(
            protected,
            security=SecurityPolicy(minimum_security=None, allowed_bands=profile.security_bands),
        )
        unfiltered = 58_000_000 if profile.name == "dst" else 34_054_795
        crossed = check(f"{profile.name}/off", graph, snapshot, control, unfiltered, watch=watched)
        if profile.name == "br" and not crossed:
            raise AssertionError("The control must exercise a threatened transit")
        if check(
            f"{profile.name}/on",
            graph,
            snapshot,
            protected,
            int(profile.expected_reward_isk),
            watch=watched,
        ):
            raise AssertionError("A threatened transit survived filtering")


def check_rules() -> None:
    graph, data = frozen_inputs()
    now = data.fetched_at
    # System 5 sits on the only two-jump path from 4 to 6. The detour takes three.
    outward = replace(
        data.contracts[0],
        origin_location_id=1004,
        destination_location_id=1006,
        reward_units=900_000_000,
        volume_units=40,
        collateral_units=100,
    )
    snapshot = replace(
        data,
        contracts=(outward,),
        system_kills_fetched_at=now,
        system_kill_activity=(SystemKillActivity(5, 10, 0, 0),),
    )
    base = PlanningConstraints(
        start_system_id=4,
        cargo_capacity_units=100,
        collateral_budget_units=100,
        horizon_seconds=65,
        snapshot_time=now,
        travel=TravelTimeModel(10, 1),
    )
    watch = frozenset({5})
    if not check("direct", graph, snapshot, base, 9_000_000, watch=watch, expected_seconds=42):
        raise AssertionError("The control missed system 5")
    reports = observed_security_policy(
        snapshot,
        minimum_security=0.45,
        threat_categories=frozenset({ThreatCategory.SUICIDE_GANK}),
        threat_min_events=1,
    )
    activity = observed_security_policy(snapshot, minimum_security=0.45, activity_threshold=10)
    for label, policy in (("zkill", reports), ("activity", activity)):
        detour = replace(base, security=policy)
        if check(label, graph, snapshot, detour, 9_000_000, watch=watch, expected_seconds=62):
            raise AssertionError(f"{label} ignored system 5")
        check(label + "/tight", graph, snapshot, replace(detour, horizon_seconds=50), 0)

    check(
        "open",
        graph,
        snapshot,
        replace(base, return_to_start=False),
        9_000_000,
        expected_seconds=22,
    )
    check("waypoint", graph, snapshot, replace(base, required_system_ids=frozenset({2})), 0)
    second = replace(outward, contract_id=9999, reward_units=600_000_000)
    same_lane = replace(snapshot, contracts=(outward, second))
    funded = replace(base, collateral_budget_units=200)
    check("shared", graph, same_lane, funded, 15_000_000)
    check("cargo", graph, same_lane, replace(funded, cargo_capacity_units=60), 9_000_000)
    check("parcels", graph, same_lane, replace(funded, max_simultaneous_contracts=1), 9_000_000)
    back = replace(second, origin_location_id=1006, destination_location_id=1004)
    loop = replace(snapshot, contracts=(outward, back))
    rolling = replace(base, collateral_mode=CollateralMode.ROLLING)
    check("locked", graph, loop, base, 9_000_000)
    check("rolling", graph, loop, rolling, 15_000_000)
    expired = replace(back, date_expired=now + timedelta(seconds=22))
    check("expiry", graph, replace(loop, contracts=(outward, expired)), rolling, 9_000_000)


if __name__ == "__main__":
    print("case eligible reward_ISK flight_s planning_ms flagged_transits")
    check_rules()
    check_empire()
