"""Check route timing against a hand-calculated pilot itinerary."""

from dataclasses import replace
from datetime import datetime, timedelta

from eve_courier_optimizer.domain import (
    ActionKind,
    CollateralMode,
    PlannedAction,
    PlannedWaypoint,
    TravelLegKind,
)
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import simulate_and_verify
from tests.support.scenarios import make_contract, make_snapshot, reward_constraints


def test_only_contract_actions_charge_service_time(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    # Each jump takes 10 seconds. The listing closes at 11 seconds, so the
    # pilot must accept it on arrival in Beta, before pickup service ends.
    job = replace(make_contract(now, 7, 102, 103), date_expired=now + timedelta(seconds=11))
    constraints = replace(
        reward_constraints(now, horizon=42, mode=CollateralMode.ROLLING),
        required_system_ids=frozenset({2}),
        return_to_start=True,
    )
    problem = RouteProblem.from_snapshot(make_snapshot(now, job), tiny_graph, constraints)
    visits = (
        PlannedWaypoint(2),
        PlannedAction(ActionKind.PICKUP, 7),
        PlannedAction(ActionKind.DELIVERY, 7),
    )

    replay = simulate_and_verify(problem, tiny_graph, visits, (7,))

    assert replay.report.valid, replay.report.violations
    assert replay.finish_seconds == constraints.horizon_seconds
    assert [
        (leg.kind, leg.arrival_seconds, leg.completion_seconds) for leg in replay.travel_legs
    ] == [
        (TravelLegKind.WAYPOINT, 10, 10),
        (TravelLegKind.PICKUP, 10, 11),
        (TravelLegKind.DELIVERY, 21, 22),
        (TravelLegKind.FINISH, 42, 42),
    ]
    assert [step.sequence for step in replay.steps] == [1, 2]
    assert [step.collateral_after_units for step in replay.steps] == [job.collateral_units, 0]
