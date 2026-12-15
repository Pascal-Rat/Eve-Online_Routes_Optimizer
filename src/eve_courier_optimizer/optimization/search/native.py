"""Translate one immutable planning problem to dense C++ indices and replay every answer."""

from __future__ import annotations

import math
import time
from enum import IntEnum
from typing import TYPE_CHECKING, NamedTuple

from eve_courier_optimizer._native import Problem
from eve_courier_optimizer.domain import (
    ActionKind,
    CollateralMode,
    PlannedAction,
    PlannedVisit,
    PlannedWaypoint,
)
from eve_courier_optimizer.optimization.search import SearchResult
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import VerifiedRoute

if TYPE_CHECKING:
    from eve_courier_optimizer._bounds import TourBound


class _Kind(IntEnum):
    """Wire values from Kind in native/problem.hpp."""

    OPTIONAL = 0
    ACCEPTED = 1
    ABOARD = 2
    WAYPOINT = 3


class JobRow(NamedTuple):
    """Ordered fields consumed by the C++ Job constructor."""

    pickup: int
    delivery: int
    volume: int
    collateral: int
    reward: int
    last_pickup: int
    due: int
    kind: _Kind


MAX_SEARCH_SECONDS = 86_400.0


def _seconds(deadline: float) -> float:
    return min(MAX_SEARCH_SECONDS, max(0.0, deadline - time.perf_counter()))


class NativeSearch:
    """One indexed problem for insertion, exact selection and route repair."""

    def __init__(
        self,
        problem: RouteProblem,
        graph: UniverseGraph,
        engine: Problem,
        visits: dict[int, PlannedVisit],
        optional: dict[int, int],
    ) -> None:
        self.problem = problem
        self.graph = graph
        self.engine = engine
        self.visits = visits
        self.codes = {visit: code for code, visit in visits.items()}
        self.optional = optional
        self.contracts = {index: cid for cid, index in optional.items()}

    @classmethod
    def prepare(cls, p: RouteProblem, graph: UniverseGraph) -> NativeSearch:
        c = p.constraints
        horizon = c.horizon_seconds
        rolling = c.collateral_mode == CollateralMode.ROLLING
        systems = {c.start_system_id: 0}
        for system in sorted(c.mandatory_system_ids(p.active_shipments) | p.endpoint_system_ids):
            systems.setdefault(system, len(systems))
        jobs: list[JobRow] = []
        visits: dict[int, PlannedVisit] = {}
        optional: dict[int, int] = {}
        active = sorted(p.active_shipments, key=lambda s: s.deadline)
        accepted = {s.contract.contract_id: s for s in active}
        ordered = [s.contract for s in active] + sorted(p.contracts, key=lambda j: -j.reward_units)
        if len({job.contract_id for job in ordered}) != len(ordered):
            raise ValueError("contracts cannot be both optional and active or have duplicate IDs")
        for system in sorted(c.intermediate_waypoints):
            index = systems[system]
            visits[len(jobs) + 1] = PlannedWaypoint(system)
            jobs.append(JobRow(index, index, 0, 0, 0, horizon, horizon, _Kind.WAYPOINT))
        for job in ordered:
            cid = job.contract_id
            shipment = accepted.get(cid)
            code = len(jobs) + 1
            if shipment is None:
                optional[cid] = code - 1
                kind = _Kind.OPTIONAL
                due = job.delivery_window_seconds
            else:
                kind = _Kind.ABOARD if shipment.picked else _Kind.ACCEPTED
                due = shipment.last_delivery_second(c.snapshot_time)
            expiry = (
                job.last_pickup_second(c.snapshot_time) if rolling and not shipment else horizon
            )
            destination = systems[job.destination_system_id]
            origin = destination if kind == _Kind.ABOARD else systems[job.origin_system_id]
            jobs.append(
                JobRow(
                    pickup=origin,
                    delivery=destination,
                    volume=job.volume_units,
                    collateral=job.collateral_units,
                    reward=job.reward_units,
                    last_pickup=min(expiry, horizon),
                    due=min(due, horizon),
                    kind=kind,
                )
            )
            if kind != _Kind.ABOARD:
                visits[code] = PlannedAction(ActionKind.PICKUP, cid)
            visits[-code] = PlannedAction(ActionKind.DELIVERY, cid)
        # A missing directed leg can never fit, even on an otherwise open route.
        unreachable = max(
            max(p.jump_matrix.values(), default=0), horizon // c.travel.seconds_per_jump + 1
        )
        matrix = [[p.jump_matrix.get((a, b), unreachable) for b in systems] for a in systems]
        parcel_limit = c.max_simultaneous_contracts
        finish = c.terminal_system_id
        try:
            engine = Problem(
                distance=matrix,
                jobs=jobs,
                finish=systems[finish] if finish is not None else -1,
                horizon=horizon,
                jump=c.travel.seconds_per_jump,
                service=c.travel.service_seconds,
                parcels=parcel_limit if parcel_limit is not None else len(jobs),
                cargo=c.cargo_capacity_units,
                collateral=c.collateral_budget_units,
                rolling=rolling,
            )
        except (TypeError, OverflowError) as exc:
            raise ValueError("Planning inputs exceed the native integer range") from exc
        return cls(p, graph, engine, visits, optional)

    def decode(self, route: list[int]) -> tuple[tuple[PlannedVisit, ...], tuple[int, ...]]:
        visits = tuple(self.visits[code] for code in route)
        selected = tuple(
            sorted(
                v.contract_id
                for v in visits
                if isinstance(v, PlannedAction)
                and v.action == ActionKind.PICKUP
                and v.contract_id in self.optional
            )
        )
        return visits, selected

    def construct(self, *, deadline: float = math.inf) -> VerifiedRoute | None:
        order = [self.optional[s.contract.contract_id] for s in self.problem.rank_contracts()]
        if len(order) != len(self.optional):
            order = list(self.optional.values())
        route = self.engine.construct(order, _seconds(deadline))
        return (
            None
            if route is None
            else VerifiedRoute.verify(self.problem, self.graph, *self.decode(route))
        )

    def collateral_bound(self, seconds: float) -> tuple[int, tuple[int, ...]] | None:
        result = self.engine.collateral_bound(seconds)
        if result is None:
            return None
        ceiling, indices = result
        ids = tuple(self.contracts[index] for index in indices)
        return ceiling, ids

    def system_bound(
        self,
        incumbent: VerifiedRoute | None,
        *,
        deadline: float,
        limit: float,
        seed: int,
        workers: int,
        log: bool,
    ) -> TourBound:
        from eve_courier_optimizer._bounds import bound_tour

        visits = None
        if incumbent is not None:
            incumbent.require_problem(self.problem)
            visits = [self.codes[v] for v in incumbent.simulation.visits]
        seconds = min(limit, _seconds(deadline) / 2)
        return bound_tour(self.engine, visits, seconds, seed & 0x7FFFFFFF, workers, log)

    def _floor(self, incumbent: VerifiedRoute | None) -> int:
        if incumbent is None:
            return -1
        incumbent.require_problem(self.problem)
        return incumbent.quality[0]

    def batches(self, incumbent: VerifiedRoute | None, seconds: float) -> SearchResult | None:
        start = time.perf_counter()
        result = self.engine.batches(self._floor(incumbent), seconds)
        return self._result(start, result) if result is not None else None

    def exact(self, incumbent: VerifiedRoute | None, seconds: float) -> SearchResult:
        start = time.perf_counter()
        return self._result(
            start, self.engine.exact(self._floor(incumbent), min(MAX_SEARCH_SECONDS, seconds))
        )

    def _result(
        self, start: float, result: tuple[bool, int, list[int] | None, int]
    ) -> SearchResult:
        complete, reward, route, states = result
        visits, ids = self.decode(route) if route is not None else ((), ())
        return SearchResult(
            reward if route is not None else None,
            reward if complete and reward >= 0 else None,
            visits,
            ids,
            complete,
            states,
            time.perf_counter() - start,
        )

    def prefers_system_tour(self, incumbent: VerifiedRoute) -> bool:
        return len(self.problem.contracts) > self.engine.max_tasks and len(
            self.problem.endpoint_system_ids
        ) <= len(incumbent.selected_contract_ids)

    def fits_task_mask(self, incumbent: VerifiedRoute) -> bool:
        # The mask holds one slot per selected job or mandatory task, not per candidate.
        mandatory = len(self.problem.active_shipments) + len(
            self.problem.constraints.intermediate_waypoints
        )
        return len(incumbent.selected_contract_ids) + mandatory <= self.engine.max_tasks

    def shorten(self, incumbent: VerifiedRoute, seconds: float) -> tuple[VerifiedRoute, bool]:
        """Minimize jumps for a fixed manifest without changing its reward proof."""
        incumbent.require_problem(self.problem)
        selected = sorted(self.optional[cid] for cid in incumbent.selected_contract_ids)
        jumps = sum(len(leg.jump_path) - 1 for leg in incumbent.simulation.travel_legs)
        complete, route = self.engine.shorten(selected, jumps, min(MAX_SEARCH_SECONDS, seconds))
        if route is None:
            return incumbent, complete
        shorter = VerifiedRoute.verify(self.problem, self.graph, *self.decode(route))
        if set(shorter.selected_contract_ids) != set(incumbent.selected_contract_ids):
            raise RuntimeError("duration refinement changed the selected contracts")
        return shorter, complete

    def repair(
        self,
        incumbent: VerifiedRoute | None,
        proposal: tuple[int, ...],
        *,
        ceiling: int,
        seed: int,
        deadline: float,
    ) -> VerifiedRoute | None:
        if not incumbent or time.perf_counter() >= deadline:
            return incumbent
        incumbent.require_problem(self.problem)
        # An independently verified incumbent can visit a waypoint in transit.
        # Keep such a route unchanged if it has no explicit marker for reinsertion.
        if not self.problem.constraints.intermediate_waypoints.issubset(
            v.system_id for v in incumbent.simulation.visits if isinstance(v, PlannedWaypoint)
        ):
            return incumbent
        if any(visit not in self.codes for visit in incumbent.simulation.visits):
            return incumbent
        route = [self.codes[v] for v in incumbent.simulation.visits]
        preferred = [self.optional[cid] for cid in proposal if cid in self.optional]
        answer = self.engine.repair(
            route, preferred, min(ceiling, 1 << 62), seed & 0xFFFFFFFF, _seconds(deadline)
        )
        if answer is None or answer == route:
            return incumbent
        improved = VerifiedRoute.verify(self.problem, self.graph, *self.decode(answer))
        return improved if improved.quality > incumbent.quality else incumbent
