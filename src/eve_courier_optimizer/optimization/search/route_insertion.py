"""One pickup/delivery insertion operation for both construction and local search."""

from __future__ import annotations

import math
import time
from random import Random
from typing import NamedTuple

from eve_courier_optimizer.domain import (
    ActionKind,
    CollateralMode,
    PlannedAction,
    PlannedVisit,
    PlannedWaypoint,
)
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import VerifiedRoute, simulate_and_verify


class _Stop(NamedTuple):
    system: int
    visit: PlannedVisit | None = None
    cargo: int = 0
    funds: int = 0
    parcels: int = 0
    service: int = 0
    latest: float = math.inf

    @property
    def job(self) -> int | None:
        return self.visit.contract_id if isinstance(self.visit, PlannedAction) else None


class _Gap(NamedTuple):
    origin: int
    destination: int
    travel: int
    cargo: int
    funds: int
    parcels: int
    elapsed: int


type _Route = list[_Stop]
type _Schedule = tuple[int, list[_Gap]]


class _Insertion:
    def __init__(self, problem: RouteProblem, graph: UniverseGraph, seed: int) -> None:
        self.problem = problem
        self.graph = graph
        self.rng = Random(seed)
        self.jobs = {j.contract_id: j for j in problem.contracts}
        active = {a.contract.contract_id: a for a in problem.active_shipments}
        c = problem.constraints
        self.rolling = c.collateral_mode == CollateralMode.ROLLING
        self.parcels = c.max_simultaneous_contracts or len(self.jobs) + len(active)
        self.service = c.travel.service_seconds
        # The extra column represents an open finish, reachable in zero seconds.
        systems = sorted(
            {s for pair in problem.jump_matrix for s in pair}
            | {c.start_system_id}
            | set(c.required_system_ids)
        )
        index = {s: i for i, s in enumerate(systems)}
        self.travel = [
            [
                problem.jump_matrix.get((a, b), c.horizon_seconds + 1) * c.travel.seconds_per_jump
                for b in systems
            ]
            + [0]
            for a in systems
        ]
        self.finish = len(systems) if c.terminal_system_id is None else index[c.terminal_system_id]
        self.start = _Stop(index[c.start_system_id])
        self.stops: dict[PlannedVisit, _Stop] = {}
        self.pickups: dict[int, _Stop] = {}
        self.drops: dict[int, _Stop] = {}
        for j in (*problem.contracts, *(a.contract for a in active.values())):
            i = j.contract_id
            accept = self.rolling and i not in active
            pickup = PlannedAction(ActionKind.PICKUP, i)
            drop = PlannedAction(ActionKind.DELIVERY, i)
            due = (
                active[i].last_delivery_second(c.snapshot_time)
                if i in active
                else (c.horizon_seconds if self.rolling else j.days_to_complete * 86400)
            )
            self.stops[pickup] = self.pickups[i] = _Stop(
                index.get(j.origin_system_id, index[c.start_system_id]),
                pickup,
                j.volume_units,
                j.collateral_units if accept else 0,
                1,
                self.service,
                j.last_pickup_second(c.snapshot_time) + self.service if accept else math.inf,
            )
            self.stops[drop] = self.drops[i] = _Stop(
                index[j.destination_system_id],
                drop,
                -j.volume_units,
                -j.collateral_units if self.rolling else 0,
                -1,
                self.service,
                due,
            )

        self.base = [self.start]
        for shipment in sorted(active.values(), key=lambda a: a.deadline):
            i = shipment.contract.contract_id
            if not shipment.picked:
                self.base.append(self.pickups[i])
            self.base.append(self.drops[i])
        self.required: list[_Stop] = []
        for s in sorted(c.required_system_ids - {c.start_system_id, c.terminal_system_id}):
            waypoint = PlannedWaypoint(s)
            self.stops[waypoint] = _Stop(index[s], waypoint)
            self.required.append(self.stops[waypoint])
        self.base.extend(self.required)

    def schedule(self, route: _Route) -> _Schedule | None:
        p = self.problem
        cargo, count = p.initial_cargo_units, p.initial_parcel_count
        funds = p.initial_collateral_units if self.rolling else 0
        elapsed = 0
        gaps: list[_Gap] = []
        for i, stop in enumerate(route):
            elapsed += stop.service
            if elapsed > stop.latest:
                return None
            cargo += stop.cargo
            funds += stop.funds
            count += stop.parcels
            dest = route[i + 1].system if i + 1 < len(route) else self.finish
            travel = self.travel[stop.system][dest]
            gaps.append(_Gap(stop.system, dest, travel, cargo, funds, count, elapsed))
            elapsed += travel
        return (elapsed, gaps) if elapsed <= p.constraints.horizon_seconds else None

    def insert(
        self, job: int, route: _Route, schedule: _Schedule
    ) -> tuple[_Route, _Schedule] | None:
        """Scan delivery gaps once, remembering the cheapest compatible earlier pickup."""
        duration, gaps = schedule
        c = self.problem.constraints
        slack = c.horizon_seconds - duration - 2 * self.service
        if slack < 0:
            return None
        pickup, drop = self.pickups[job], self.drops[job]
        a, b = pickup.system, drop.system
        travel = self.travel
        cost = pickup_cost = slack + 1
        pickup_slot = 0
        pair = None
        for slot, (x, y, old, load, locked, count, elapsed) in enumerate(gaps):
            if (
                load + pickup.cargo > c.cargo_capacity_units
                or locked + pickup.funds > c.collateral_budget_units
                or count >= self.parcels
            ):
                # No pickup before this gap can remain on board through it.
                pickup_cost = slack + 1
                continue
            if pickup_cost <= slack:
                delta = pickup_cost + travel[x][b] + travel[b][y] - old
                if delta < cost or (delta == cost and self.rng.random() < 0.28):
                    cost, pair = delta, (pickup_slot, slot)
            approach = travel[x][a]
            if elapsed + approach + self.service > pickup.latest:
                continue
            # A pickup and delivery in the same gap replace just one arc.
            delta = approach + travel[a][b] + travel[b][y] - old
            if delta < cost or (delta == cost and self.rng.random() < 0.28):
                cost, pair = delta, (slot, slot)
            delta = approach + travel[a][y] - old
            if delta < pickup_cost or (delta == pickup_cost and self.rng.random() < 0.28):
                pickup_cost, pickup_slot = delta, slot
        if cost > slack or pair is None:
            return None
        first, last = pair
        trial = (
            route[: first + 1] + [pickup] + route[first + 1 : last + 1] + [drop] + route[last + 1 :]
        )
        updated = self.schedule(trial)
        return (trial, updated) if updated is not None else None

    def selected(self, route: _Route) -> set[int]:
        return {i for stop in route if (i := stop.job) is not None and i in self.jobs}

    def remove(self, route: _Route) -> _Route:
        present = sorted(self.selected(route))
        if not present:
            return route
        remove = set(self.rng.sample(present, self.rng.randint(1, min(9, len(present)))))
        route = [stop for stop in route if stop.job not in remove]
        seen = {stop.system for stop in route}
        return route + [stop for stop in self.required if stop.system not in seen]

    def fill(
        self, route: _Route, order: list[int], deadline: float
    ) -> tuple[_Route, tuple[int, int]]:
        schedule = self.schedule(route)
        if schedule is None:
            return route, (-1, 0)
        selected = self.selected(route)
        available = (
            self.problem.constraints.collateral_budget_units
            - self.problem.initial_collateral_units
            - sum(self.jobs[i].collateral_units for i in selected)
        )
        for index, i in enumerate(order):
            if index and time.perf_counter() >= deadline:
                break
            if i in selected or (not self.rolling and self.jobs[i].collateral_units > available):
                continue
            added = self.insert(i, route, schedule)
            if added:
                route, schedule = added
                selected.add(i)
                available -= self.jobs[i].collateral_units
        reward = self.problem.committed_reward_units + sum(
            self.jobs[i].reward_units for i in selected
        )
        return route, (reward, -schedule[0])

    def verify(self, route: _Route) -> VerifiedRoute | None:
        ids = tuple(sorted(self.selected(route)))
        visits = tuple(stop.visit for stop in route if stop.visit is not None)
        sim = simulate_and_verify(self.problem, self.graph, visits, ids)
        return VerifiedRoute(ids, sim, self.problem) if sim.report.valid else None


def construct_incumbent(
    problem: RouteProblem, graph: UniverseGraph, *, deadline: float = math.inf
) -> VerifiedRoute | None:
    search = _Insertion(problem, graph, 0)
    best = search.verify(search.base)
    rates = {s.contract.contract_id: s.reward_per_hour_isk for s in problem.scores}
    jobs = search.jobs
    for order in (
        sorted(jobs, key=lambda i: (-rates.get(i, 0), -jobs[i].reward_units, i)),
        sorted(jobs, key=lambda i: -jobs[i].reward_units),
        sorted(jobs, key=lambda i: -jobs[i].reward_units / max(1, jobs[i].collateral_units)),
    ):
        route, quality = search.fill(search.base, order, deadline)
        if not best or quality > best.quality:
            best = search.verify(route) or best
        if time.perf_counter() >= deadline or (
            best and len(best.selected_contract_ids) == len(jobs)
        ):
            break
    return best


def repair(
    problem: RouteProblem,
    graph: UniverseGraph,
    incumbent: VerifiedRoute | None,
    proposal: tuple[int, ...],
    *,
    ceiling: int,
    seed: int,
    deadline: float,
) -> VerifiedRoute | None:
    """Rebuild around the system tour's proposal, periodically exploring outside it."""
    search = _Insertion(problem, graph, seed)
    # A proposal may fit as a whole, or only its most valuable jobs may fit.
    # Split the allowance between those two orders. Both use the same insertion scan.
    midpoint = (time.perf_counter() + deadline) / 2 if proposal else deadline
    best = _repair_pass(search, incumbent, proposal, ceiling, midpoint, shuffle=True)
    if not proposal or time.perf_counter() >= deadline or (best and best.quality[0] >= ceiling):
        return best
    search.rng.seed(seed)
    ranked = _repair_pass(search, incumbent, proposal, ceiling, deadline, shuffle=False)
    return ranked if ranked and (not best or ranked.quality > best.quality) else best


def _repair_pass(
    search: _Insertion,
    incumbent: VerifiedRoute | None,
    proposal: tuple[int, ...],
    ceiling: int,
    deadline: float,
    *,
    shuffle: bool,
) -> VerifiedRoute | None:
    rng = search.rng
    target = set(proposal)
    preferred = sorted(target)
    best = incumbent
    champion = (
        [search.start] + [search.stops[v] for v in best.simulation.visits] if best else search.base
    )
    current, quality = search.base, (-1, 0)
    for iteration in range(10_000):
        if time.perf_counter() >= deadline or (best and best.quality[0] >= ceiling):
            break
        restart = iteration % 11 == 0
        route = (
            search.base if restart else search.remove(champion if rng.random() < 0.30 else current)
        )
        weight = rng.choice([0.2, 0.5, 0.95, 1.4])
        order = sorted(
            search.jobs,
            key=lambda i: -search.jobs[i].reward_units * (0.15 + rng.random()) ** weight,
        )
        if preferred and iteration % 4 != 3:
            if shuffle and restart:
                rng.shuffle(preferred)
            else:
                preferred = [i for i in order if i in target]
            order = preferred + [i for i in order if i not in target]
        route, candidate = search.fill(route, order, deadline)
        if candidate >= quality or restart or rng.random() < 0.08:
            current, quality = route, candidate
        if not best or candidate > best.quality:
            verified = search.verify(route)
            if verified:
                best, champion = verified, route
    return best
