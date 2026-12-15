"""Use native insertion when available. A portable install only needs a verified CP-SAT hint."""

import math
import time
from collections.abc import Iterator
from heapq import nsmallest
from random import Random

from eve_courier_optimizer.domain import (
    ActionKind,
    PlannedAction,
    PlannedVisit,
    PlannedWaypoint,
    RoutableContract,
    TravelLegKind,
)
from eve_courier_optimizer.optimization.search.native import NativeSearch
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import VerifiedRoute, simulate_and_verify


class RouteBuilder:
    def __init__(self, problem: RouteProblem, graph: UniverseGraph) -> None:
        self.native = NativeSearch.prepare(problem, graph)
        self.problem = problem
        self.graph = graph

    def construct(self, *, deadline: float = math.inf) -> VerifiedRoute | None:
        if self.native:
            return self.native.construct(deadline=deadline)
        jobs = sorted(self.problem.contracts, key=lambda job: -job.reward_units)
        return self._hint(jobs, deadline)

    def repair(
        self,
        incumbent: VerifiedRoute | None,
        proposal: tuple[int, ...],
        *,
        ceiling: int,
        seed: int,
        deadline: float,
    ) -> VerifiedRoute | None:
        if self.native:
            return self.native.repair(
                incumbent, proposal, ceiling=ceiling, seed=seed, deadline=deadline
            )
        # Try to realize the system tour's proposal before building a full event model.
        preferred = set(proposal)
        jobs = [job for job in self.problem.contracts if job.contract_id in preferred]
        rng = Random(seed)
        for attempt in range(len(jobs)):
            if time.perf_counter() >= deadline:
                break
            hint = self._hint(jobs, deadline, reverse=bool(attempt % 2))
            if hint and (incumbent is None or hint.quality > incumbent.quality):
                incumbent = hint
            if incumbent and incumbent.quality[0] >= ceiling:
                break
            rng.shuffle(jobs)
        return incumbent

    def _hint(
        self, jobs: list[RoutableContract], deadline: float, *, reverse: bool = False
    ) -> VerifiedRoute | None:
        """Insert pairs in detour order. Only replay decides whether a hint is legal."""
        p = self.problem
        visits: list[PlannedVisit] = []
        for shipment in sorted(p.active_shipments, key=lambda s: s.deadline):
            cid = shipment.contract.contract_id
            if not shipment.picked:
                visits.append(PlannedAction(ActionKind.PICKUP, cid))
            visits.append(PlannedAction(ActionKind.DELIVERY, cid))
        visits.extend(
            PlannedWaypoint(i)
            for i in sorted(p.constraints.intermediate_waypoints, reverse=reverse)
        )
        initial = simulate_and_verify(p, self.graph, tuple(visits), ())
        if not initial.report.valid:
            return None
        best = VerifiedRoute((), initial, p)
        for index, job in enumerate(jobs):
            if index and time.perf_counter() >= deadline:
                break
            pickup = PlannedAction(ActionKind.PICKUP, job.contract_id)
            delivery = PlannedAction(ActionKind.DELIVERY, job.contract_id)
            ids = tuple(sorted((*best.selected_contract_ids, job.contract_id)))
            route = best.simulation.visits
            for i, j in self._positions(best, job, deadline):
                trial = (*route[:i], pickup, *route[i:j], delivery, *route[j:])
                sim = simulate_and_verify(p, self.graph, trial, ids)
                if sim.report.valid:
                    best = VerifiedRoute(ids, sim, p)
                    break
                if time.perf_counter() >= deadline:
                    break
        return best

    def _positions(
        self, route: VerifiedRoute, job: RoutableContract, deadline: float
    ) -> list[tuple[int, int]]:
        p = self.problem
        c = p.constraints
        # The final destination can be open. Its incoming leg then costs zero.
        path = [c.start_system_id]
        path.extend(
            leg.to_system_id
            for leg in route.simulation.travel_legs
            if leg.kind != TravelLegKind.FINISH
        )
        spare = c.horizon_seconds - route.simulation.finish_seconds - 2 * c.travel.service_seconds
        extra = spare // c.travel.seconds_per_jump
        a, b = job.origin_system_id, job.destination_system_id

        def detour(x: int, via: int, pos: int) -> int:
            y = path[pos + 1] if pos + 1 < len(path) else c.terminal_system_id
            unreachable = c.horizon_seconds + 1
            added = p.jump_matrix.get((x, via), unreachable)
            if y is not None:
                added += p.jump_matrix.get((via, y), unreachable) - p.jump_matrix.get((x, y), 0)
            return added

        def pairs() -> Iterator[tuple[int, int, int]]:
            for i, source in enumerate(path):
                if i and time.perf_counter() >= deadline:
                    break
                pickup = detour(source, a, i)
                for j in range(i, len(path)):
                    cost = pickup + detour(a if i == j else path[j], b, j)
                    if cost <= extra:
                        yield cost, j - i, i

        # Keep a linear shortlist even for oversized problems on the fallback path.
        return [(i, i + span) for _, span, i in nsmallest(2 * len(path), pairs())]
