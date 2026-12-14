from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from eve_courier_optimizer.domain import (
    ActiveShipment,
    CollateralMode,
    PlannedWaypoint,
    RoutableContract,
)
from eve_courier_optimizer.optimization.models.events import END, START, EventCatalog
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from tests.support.scenarios import make_contract, make_snapshot, optimizer_constraints


def test_replan_accounts_for_accepted_funds_and_packages_only_once(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    onboard = RoutableContract.resolve(make_contract(now, 1, 105, 102), 5, 2)
    waiting = RoutableContract.resolve(make_contract(now, 2, 102, 103), 2, 3)
    active = (
        ActiveShipment(onboard, now + timedelta(seconds=20)),
        ActiveShipment(waiting, now + timedelta(seconds=30), picked=False),
    )
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, onboard, waiting),
        tiny_graph,
        optimizer_constraints(now, mode=CollateralMode.ROLLING),
        active_shipments=active,
    )
    catalog = EventCatalog(problem)
    assert problem.contracts == ()
    assert problem.constraints.mandatory_system_ids(active) == {1, 2, 3}
    assert set(catalog.pickups) == {2}
    pickup = catalog.events[catalog.pickups[2]]
    assert (pickup.cargo_delta, pickup.collateral_delta, pickup.parcel_delta) == (10, 0, 1)
    assert not pickup.is_optional
    assert problem.initial_load.contract_ids == {1, 2}
    assert problem.initial_cargo_units == 10
    assert problem.initial_parcel_count == 1
    assert problem.initial_collateral_units == 200
    assert problem.committed_reward_units == 1000
    for cid, expected in ((1, 20), (2, 30)):
        drop = catalog.events[catalog.deliveries[cid]]
        assert (drop.cargo_delta, drop.collateral_delta, drop.parcel_delta) == (-10, -100, -1)
        assert drop.latest_completion == expected


@pytest.mark.parametrize("mode", list(CollateralMode))
def test_public_acceptance_windows_and_waypoint_identity(
    now: datetime, tiny_graph: UniverseGraph, mode: CollateralMode
) -> None:
    listing = replace(make_contract(now, 1, 102, 103), date_expired=now + timedelta(seconds=11))
    constraints = replace(
        optimizer_constraints(now, mode=mode),
        required_system_ids=frozenset({1, 2, 3}),
        return_to_start=False,
        finish_system_id=3,
    )
    problem = RouteProblem.from_snapshot(make_snapshot(now, listing), tiny_graph, constraints)
    catalog = EventCatalog(problem)
    pickup = catalog.events[catalog.pickups[1]]
    delivery = catalog.events[catalog.deliveries[1]]
    assert pickup.visit is not None and delivery.visit is not None
    assert set(catalog.waypoints) == {2}
    assert catalog.incumbent_nodes((pickup.visit, PlannedWaypoint(2), delivery.visit)) == [
        START,
        catalog.waypoints[2],
        pickup.node_id,
        delivery.node_id,
        END,
    ]
    if mode is CollateralMode.ROLLING:
        # Arrive by second 10, immediately before expiry, then spend one second in service.
        assert pickup.latest_completion == 11
        assert delivery.latest_completion is None
        assert (pickup.collateral_delta, delivery.collateral_delta) == (100, -100)
    else:
        assert pickup.latest_completion is None
        assert delivery.latest_completion == 86400
        assert pickup.collateral_delta == delivery.collateral_delta == 0
