"""One description of the stops used by insertion and the exact event model.

Nodes 0 and 1 mark departure and arrival, even on a loop. A picked shipment
has only a delivery. An accepted pickup never reserves collateral twice.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from eve_courier_optimizer.domain import (
    ActionKind,
    CollateralMode,
    PlannedAction,
    PlannedVisit,
    PlannedWaypoint,
)
from eve_courier_optimizer.routing.route_problem import RouteProblem

START: Final = 0
END: Final = 1


@dataclass(frozen=True, slots=True)
class RouteEvent:
    node_id: int
    label: str
    system_id: int | None
    visit: PlannedVisit | None = None
    cargo_delta: int = 0
    collateral_delta: int = 0
    parcel_delta: int = 0
    service_seconds: int = 0
    latest_completion: int | None = None
    is_optional: bool = False

    @property
    def contract_id(self) -> int | None:
        return self.visit.contract_id if isinstance(self.visit, PlannedAction) else None


class EventCatalog:
    """Assign stable node IDs and index both ends of each parcel's journey."""

    def __init__(self, problem: RouteProblem) -> None:
        constraints = problem.constraints
        service = constraints.travel.service_seconds
        rolling = constraints.collateral_mode is CollateralMode.ROLLING
        events = [
            RouteEvent(START, "start", constraints.start_system_id),
            RouteEvent(END, "end", constraints.terminal_system_id),
        ]
        self.pickups: dict[int, int] = {}
        self.deliveries: dict[int, int] = {}
        active = {s.contract.contract_id: s for s in problem.active_shipments}
        duplicate = active.keys() & {j.contract_id for j in problem.contracts}
        if duplicate:
            raise ValueError(f"contracts cannot be both optional and active: {sorted(duplicate)}")

        for job in (*problem.contracts, *(s.contract for s in problem.active_shipments)):
            cid = job.contract_id
            shipment = active.get(cid)
            optional = shipment is None
            if shipment is None or not shipment.picked:
                accept_here = optional and rolling
                pickup_deadline = (
                    job.last_pickup_second(constraints.snapshot_time) + service
                    if accept_here
                    else None
                )
                self.pickups[cid] = len(events)
                events.append(
                    RouteEvent(
                        node_id=len(events),
                        label=f"pickup:{cid}" if optional else f"committed-pickup:{cid}",
                        system_id=job.origin_system_id,
                        visit=PlannedAction(ActionKind.PICKUP, cid),
                        cargo_delta=job.volume_units,
                        collateral_delta=job.collateral_units if accept_here else 0,
                        parcel_delta=1,
                        service_seconds=service,
                        is_optional=optional,
                        latest_completion=pickup_deadline,
                    )
                )
            # A new rolling delivery's deadline is relative to its actual pickup.
            due = None if rolling else job.delivery_window_seconds
            if shipment is not None:
                due = shipment.last_delivery_second(constraints.snapshot_time)
            self.deliveries[cid] = len(events)
            events.append(
                RouteEvent(
                    node_id=len(events),
                    label=f"delivery:{cid}" if optional else f"active-delivery:{cid}",
                    system_id=job.destination_system_id,
                    visit=PlannedAction(ActionKind.DELIVERY, cid),
                    cargo_delta=-job.volume_units,
                    collateral_delta=-job.collateral_units if rolling else 0,
                    parcel_delta=-1,
                    service_seconds=service,
                    latest_completion=due,
                    is_optional=optional,
                )
            )
        self.waypoints: dict[int, int] = {}
        for system in sorted(constraints.intermediate_waypoints):
            self.waypoints[system] = len(events)
            events.append(
                RouteEvent(len(events), f"waypoint:{system}", system, PlannedWaypoint(system))
            )
        self.events = tuple(events)
        self.by_visit = {e.visit: e for e in events if e.visit is not None}
        self.pickup_by_delivery = {self.deliveries[cid]: node for cid, node in self.pickups.items()}

    def incumbent_nodes(self, visits: tuple[PlannedVisit, ...]) -> list[int]:
        """Place each required waypoint at the first matching visit in a verified route."""
        guaranteed = {self.events[START].system_id, self.events[END].system_id}
        nodes = [START]
        seen: set[int] = set()
        for visit in visits:
            if isinstance(visit, PlannedWaypoint) and visit.system_id in guaranteed:
                continue
            event = self.by_visit[visit]
            assert event.system_id is not None
            waypoint = self.waypoints.get(event.system_id)
            if waypoint is not None and waypoint not in seen:
                nodes.append(waypoint)
                seen.add(waypoint)
            if event.node_id not in seen:
                nodes.append(event.node_id)
                seen.add(event.node_id)
        nodes.append(END)
        return nodes

    def arrival_windows(self, problem: RouteProblem) -> tuple[list[int], list[int]]:
        """Optimistic bounds from the start, paired actions and the required finish.

        Compute the bounds on each visit in isolation, then tighten each pair once.
        Any intervening work can only add travel or service time.
        """
        constraints = problem.constraints
        horizon = constraints.horizon_seconds
        earliest: list[int] = []
        latest: list[int] = []
        for event in self.events:
            approach = problem.travel_seconds(constraints.start_system_id, event.system_id)
            finish = problem.travel_seconds(event.system_id, constraints.terminal_system_id)
            earliest.append(horizon + 1 if approach is None else approach)
            cutoff = -1 if finish is None else horizon - finish
            if event.latest_completion is not None:
                cutoff = min(cutoff, event.latest_completion)
            latest.append(cutoff - event.service_seconds)

        for drop, pickup in self.pickup_by_delivery.items():
            first, last = self.events[pickup], self.events[drop]
            haul = problem.travel_seconds(first.system_id, last.system_id)
            if haul is None:
                earliest[drop], latest[pickup] = horizon + 1, -1
                continue
            minimum = first.service_seconds + haul
            earliest[drop] = earliest[pickup] + minimum
            latest[pickup] = min(latest[pickup], latest[drop] - minimum)
        return earliest, latest
