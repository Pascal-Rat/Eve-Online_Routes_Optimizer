"""Enumerate cheap case descriptions. Build graphs and problems only in the worker."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache, partial
from itertools import product
from pathlib import Path

from benchmarks.run_empire import FIXTURE, THREAT_CATEGORIES, load_empire_graph
from benchmarks.run_generalization import prepare_generated_case
from benchmarks.run_stress import prepare_synthetic
from eve_courier_optimizer.domain import (
    ActiveShipment,
    CollateralMode,
    ContractSnapshot,
    PlanningConstraints,
    PublicCourierContract,
    RoutableContract,
    SecurityBand,
    SecurityPolicy,
    TravelTimeModel,
    cargo_capacity_to_units,
    isk_to_units,
)
from eve_courier_optimizer.eve.snapshot_file import read_snapshot
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.security import observed_security_policy
from eve_courier_optimizer.routing.universe import UniverseGraph, load_bundled_graph
from tests.support.scenarios import make_contract, make_snapshot, make_tiny_graph

type Input = tuple[UniverseGraph, RouteProblem]


@dataclass(frozen=True)
class Case:
    suite: str
    name: str
    prepare: Callable[[], Input]

    @property
    def key(self) -> str:
        return f"{self.suite}-{self.name}"


# Each axis changes one rule while preserving the map and all other job attributes.
def small_cases() -> Iterator[Case]:
    for mode, finish, active, waypoint, service, expiry, parcels, wallet, hold, horizon in product(
        CollateralMode,
        ("loop", "open", "fixed"),
        ("none", "accepted", "aboard"),
        (False, True),
        (0, 2),
        (10, 3600),
        (1, 4),
        (70, 200),
        (40, 100),
        (55, 100),
    ):
        name = (
            f"{mode}-{finish}-{active}-via{int(waypoint)}-service{service}-expiry{expiry}"
            f"-slots{parcels}-wallet{wallet}-hold{hold}-time{horizon}"
        )
        limits = PlanningConstraints(
            start_system_id=1,
            snapshot_time=datetime(2026, 8, 6, tzinfo=UTC),
            cargo_capacity_units=hold,
            collateral_budget_units=wallet,
            horizon_seconds=horizon,
            collateral_mode=mode,
            travel=TravelTimeModel(10, service),
            return_to_start=finish == "loop",
            finish_system_id=3 if finish == "fixed" else None,
            required_system_ids=frozenset({4}) if waypoint else frozenset(),
            max_simultaneous_contracts=parcels,
            security=SecurityPolicy(0.0),
        )
        yield Case("small", name, partial(_small_problem, limits, active, expiry))


def _small_problem(limits: PlanningConstraints, active: str, expiry: int) -> Input:
    graph = make_tiny_graph()
    now = limits.snapshot_time
    # Beta is exactly one jump away. A ten-second listing expires at arrival.
    jobs = [
        PublicCourierContract(
            contract_id=index,
            origin_location_id=start,
            destination_location_id=end,
            volume_units=volume,
            collateral_units=collateral,
            reward_units=reward,
            date_expired=now + timedelta(seconds=expiry if start == 102 else 3600),
            days_to_complete=1,
        )
        for index, (start, end, volume, collateral, reward) in enumerate(
            (
                (101, 103, 40, 60, 90),
                (101, 102, 25, 35, 60),
                (102, 103, 30, 40, 75),
                (103, 101, 15, 30, 50),
                (102, 104, 0, 0, 20),
            ),
            start=1,
        )
    ]
    shipments: tuple[ActiveShipment, ...] = ()
    if active != "none":
        contract = make_contract(now, 6, 102, 103, collateral=25, volume=20, reward=35)
        shipments = (
            ActiveShipment(
                RoutableContract.resolve(contract, 2, 3),
                now + timedelta(seconds=30),
                picked=active == "aboard",
            ),
        )
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, *jobs), graph, limits, active_shipments=shipments
    )
    return graph, problem


def _generated(seed: int, swap_collateral: bool) -> Input:
    _, graph, problem = prepare_generated_case(seed, swap_collateral=swap_collateral)
    return graph, problem


def generated_cases(*, swap_collateral: bool = False) -> Iterator[Case]:
    # Includes the original 12 cases and open, fixed and closed trips on new maps.
    suite = "alternate" if swap_collateral else "generated"
    for seed in range(9301, 9373):
        yield Case(suite, str(seed), partial(_generated, seed, swap_collateral))


def scale_cases() -> Iterator[Case]:
    for shape, count in product(
        ("corridor_capacity", "clustered_locked", "clustered_rolling", "clustered_waypoints"),
        (8, 16, 24, 28, 29, 32, 40, 48, 64, 65, 96, 128, 256, 512, 1024, 1025),
    ):
        yield Case(
            "scale", f"{shape}-{count}", partial(prepare_synthetic, shape, seed=17, listings=count)
        )


@dataclass(frozen=True)
class Ship:
    cargo_m3: int
    wallet_isk: int
    jump_seconds: int


SHIPS = {
    "br": Ship(13_000, 5_000_000_000, 60),
    "dst": Ship(62_500, 10_000_000_000, 75),
    "freighter": Ship(750_000, 20_000_000_000, 110),
}


@cache
def market(path: Path | None) -> tuple[UniverseGraph, ContractSnapshot]:
    graph = load_empire_graph() if path is None else load_bundled_graph()
    snapshot = read_snapshot(path or FIXTURE)
    if graph.metadata.build_number != snapshot.sde_build_number:
        raise ValueError("the snapshot and routing map require the same SDE build")
    return graph, snapshot


def market_cases(path: Path | None) -> Iterator[Case]:
    _, snapshot = market(path)
    policies = ["off"]
    if snapshot.system_kills_fetched_at:
        policies.append("activity")
    if snapshot.threat_intel_fetched_at:
        policies.append("gates")
    for hub, ship, mode, finish, minutes, bands, avoid in product(
        ("Jita", "Amarr"),
        SHIPS,
        CollateralMode,
        ("loop", "open", "fixed"),
        (30, 60, 120),
        ("high", "highlow"),
        policies,
    ):
        name = f"{hub}-{ship}-{mode}-{finish}-{minutes}-{bands}-{avoid}"
        yield Case(
            "empire" if path is None else "snapshot",
            name,
            partial(_haul, path, hub, SHIPS[ship], mode, finish, minutes, bands, avoid),
        )


def _haul(
    path: Path | None,
    hub: str,
    ship: Ship,
    mode: CollateralMode,
    finish: str,
    minutes: int,
    bands: str,
    avoid: str,
) -> Input:
    graph, snapshot = market(path)
    start = graph.resolve_system(hub)
    other = graph.resolve_system("Amarr" if hub == "Jita" else "Jita")
    terminal = other if finish == "fixed" else None
    security = observed_security_policy(
        snapshot,
        allowed_bands=frozenset({SecurityBand.HIGH})
        if bands == "high"
        else frozenset({SecurityBand.HIGH, SecurityBand.LOW}),
        activity_threshold=10 if avoid == "activity" else None,
        threat_categories=THREAT_CATEGORIES if avoid == "gates" else frozenset(),
        threat_min_events=1 if avoid == "gates" else None,
        exempt_system_ids=frozenset({start, terminal}) if terminal else frozenset({start}),
    )
    limits = PlanningConstraints(
        start_system_id=start,
        snapshot_time=snapshot.fetched_at,
        cargo_capacity_units=cargo_capacity_to_units(ship.cargo_m3),
        collateral_budget_units=isk_to_units(ship.wallet_isk),
        horizon_seconds=minutes * 60,
        collateral_mode=mode,
        travel=TravelTimeModel(ship.jump_seconds, 30),
        security=security,
        return_to_start=finish == "loop",
        finish_system_id=terminal,
    )
    return graph, RouteProblem.from_snapshot(snapshot, graph, limits)
