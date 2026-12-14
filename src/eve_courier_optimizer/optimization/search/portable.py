"""Portable construction and local search for builds without the native engine."""

from __future__ import annotations

import math
import time
from random import Random
from typing import NamedTuple

from eve_courier_optimizer.domain import CollateralMode
from eve_courier_optimizer.optimization.models.events import END, START, EventCatalog, RouteEvent
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import VerifiedRoute, simulate_and_verify


class _Gap(NamedTuple):
    origin: int
    destination: int
    travel: int
    cargo: int
    funds: int
    parcels: int
    elapsed: int


type _Route = list[RouteEvent]
type _Schedule = tuple[int, list[_Gap]]


class PortableBuilder:
    """Reuse the catalog and dense travel lookup across construction and repair."""

    def __init__(self, problem: RouteProblem, graph: UniverseGraph) -> None:
        self.problem = problem
        self.graph = graph
        self.rng = Random(0)
        self.jobs = {j.contract_id: j for j in problem.contracts}
        constraints = problem.constraints
        self.rolling = constraints.collateral_mode is CollateralMode.ROLLING
        self.parcel_limit = (
            constraints.max_simultaneous_contracts
            if constraints.max_simultaneous_contracts is not None
            else len(self.jobs) + len(problem.active_shipments)
        )
        self.service = constraints.travel.service_seconds
        catalog = EventCatalog(problem)
        events = catalog.events
        self.start = events[START]
        self.stops = catalog.by_visit
        self.pickups = {cid: events[node] for cid, node in catalog.pickups.items()}
        self.drops = {cid: events[node] for cid, node in catalog.deliveries.items()}
        self.required = [events[node] for node in catalog.waypoints.values()]
        self.base = [self.start]
        for shipment in sorted(problem.active_shipments, key=lambda item: item.deadline):
            cid = shipment.contract.contract_id
            if not shipment.picked:
                self.base.append(self.pickups[cid])
            self.base.append(self.drops[cid])
        self.base.extend(self.required)

        # Sparse EVE IDs become dense positions for the repeated insertion scan.
        # The last column is an open finish. Unreachable legs exceed the entire budget.
        systems = sorted({e.system_id for e in events if e.system_id is not None})
        index = {s: i for i, s in enumerate(systems)}
        self.position = [
            index[e.system_id] if e.system_id is not None else len(systems) for e in events
        ]
        self.finish = self.position[END]
        self.travel = [
            [
                problem.jump_matrix.get((a, b), constraints.horizon_seconds + 1)
                * constraints.travel.seconds_per_jump
                for b in systems
            ]
            + [0]
            for a in systems
        ]

    def _schedule(self, route: _Route) -> _Schedule | None:
        load = self.problem.initial_load
        cargo, count = load.cargo_units, load.parcel_count
        funds = load.collateral_units if self.rolling else 0
        elapsed = 0
        gaps: list[_Gap] = []
        for i, stop in enumerate(route):
            elapsed += stop.service_seconds
            if stop.latest_completion is not None and elapsed > stop.latest_completion:
                return None
            cargo += stop.cargo_delta
            funds += stop.collateral_delta
            count += stop.parcel_delta
            source = self.position[stop.node_id]
            dest = self.position[route[i + 1].node_id] if i + 1 < len(route) else self.finish
            travel = self.travel[source][dest]
            gaps.append(_Gap(source, dest, travel, cargo, funds, count, elapsed))
            elapsed += travel
        return (elapsed, gaps) if elapsed <= self.problem.constraints.horizon_seconds else None

    def _insert(
        self, job: int, route: _Route, schedule: _Schedule
    ) -> tuple[_Route, _Schedule] | None:
        """Scan delivery gaps once, remembering the cheapest compatible earlier pickup."""
        duration, gaps = schedule
        constraints = self.problem.constraints
        slack = constraints.horizon_seconds - duration - 2 * self.service
        if slack < 0:
            return None
        pickup, drop = self.pickups[job], self.drops[job]
        origin, destination = self.position[pickup.node_id], self.position[drop.node_id]
        travel = self.travel
        cost = pickup_cost = slack + 1
        pickup_slot = 0
        pair = None
        for slot, (left, right, direct, load, locked, count, elapsed) in enumerate(gaps):
            if (
                load + pickup.cargo_delta > constraints.cargo_capacity_units
                or locked + pickup.collateral_delta > constraints.collateral_budget_units
                or count >= self.parcel_limit
            ):
                # No pickup before this gap can remain on board through it.
                pickup_cost = slack + 1
                continue
            if pickup_cost <= slack:
                delta = (
                    pickup_cost + travel[left][destination] + travel[destination][right] - direct
                )
                if delta < cost or (delta == cost and self.rng.random() < 0.28):
                    cost, pair = delta, (pickup_slot, slot)
            approach = travel[left][origin]
            if (
                pickup.latest_completion is not None
                and elapsed + approach + self.service > pickup.latest_completion
            ):
                continue
            # A pickup and delivery in the same gap replace just one arc.
            delta = approach + travel[origin][destination] + travel[destination][right] - direct
            if delta < cost or (delta == cost and self.rng.random() < 0.28):
                cost, pair = delta, (slot, slot)
            delta = approach + travel[origin][right] - direct
            if delta < pickup_cost or (delta == pickup_cost and self.rng.random() < 0.28):
                pickup_cost, pickup_slot = delta, slot
        if cost > slack or pair is None:
            return None
        first, last = pair
        trial = route.copy()
        # Insert the later stop first so both slots still refer to the original route.
        trial.insert(last + 1, drop)
        trial.insert(first + 1, pickup)
        updated = self._schedule(trial)
        return (trial, updated) if updated is not None else None

    def _selected(self, route: _Route) -> set[int]:
        return {cid for stop in route if stop.is_optional and (cid := stop.contract_id) is not None}

    def _remove(self, route: _Route) -> _Route:
        present = sorted(self._selected(route))
        if not present:
            return route
        remove = set(self.rng.sample(present, self.rng.randint(1, min(9, len(present)))))
        route = [stop for stop in route if stop.contract_id not in remove]
        seen = {stop.system_id for stop in route}
        return route + [stop for stop in self.required if stop.system_id not in seen]

    def _fill(
        self, route: _Route, order: list[int], deadline: float
    ) -> tuple[_Route, tuple[int, int]]:
        schedule = self._schedule(route)
        if schedule is None:
            return route, (-1, 0)
        selected = self._selected(route)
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
            added = self._insert(i, route, schedule)
            if added:
                route, schedule = added
                selected.add(i)
                available -= self.jobs[i].collateral_units
        reward = self.problem.committed_reward_units + sum(
            self.jobs[i].reward_units for i in selected
        )
        return route, (reward, -schedule[0])

    def _verify(self, route: _Route) -> VerifiedRoute | None:
        ids = tuple(sorted(self._selected(route)))
        visits = tuple(stop.visit for stop in route if stop.visit is not None)
        sim = simulate_and_verify(self.problem, self.graph, visits, ids)
        return VerifiedRoute(ids, sim, self.problem) if sim.report.valid else None

    def construct(self, *, deadline: float = math.inf) -> VerifiedRoute | None:
        """Seed search from mandatory work and three inexpensive contract orderings."""
        best = self._verify(self.base)
        rates = {s.contract.contract_id: s.reward_per_hour_isk for s in self.problem.scores}
        jobs = self.jobs
        for order in (
            sorted(jobs, key=lambda i: (-rates.get(i, 0), -jobs[i].reward_units, i)),
            sorted(jobs, key=lambda i: -jobs[i].reward_units),
            sorted(jobs, key=lambda i: -jobs[i].reward_units / max(1, jobs[i].collateral_units)),
        ):
            route, quality = self._fill(self.base, order, deadline)
            if not best or quality > best.quality:
                best = self._verify(route) or best
            if time.perf_counter() >= deadline or (
                best and len(best.selected_contract_ids) == len(jobs)
            ):
                break
        return best

    def repair(
        self,
        incumbent: VerifiedRoute | None,
        proposal: tuple[int, ...],
        *,
        ceiling: int,
        seed: int,
        deadline: float,
    ) -> VerifiedRoute | None:
        """Rebuild around the system tour's proposal, periodically exploring outside it."""
        self.rng.seed(seed)
        # A proposal may fit as a whole, or only its most valuable jobs may fit.
        # Split the allowance between those two orders. Both use the same insertion scan.
        midpoint = (time.perf_counter() + deadline) / 2 if proposal else deadline
        best = self._repair_pass(incumbent, proposal, ceiling, midpoint, shuffle=True)
        if not proposal or time.perf_counter() >= deadline or (best and best.quality[0] >= ceiling):
            return best
        self.rng.seed(seed)
        ranked = self._repair_pass(incumbent, proposal, ceiling, deadline, shuffle=False)
        return ranked if ranked and (not best or ranked.quality > best.quality) else best

    def _repair_pass(
        self,
        incumbent: VerifiedRoute | None,
        proposal: tuple[int, ...],
        ceiling: int,
        deadline: float,
        *,
        shuffle: bool,
    ) -> VerifiedRoute | None:
        rng = self.rng
        target = set(proposal)
        preferred = sorted(target)
        best = incumbent
        champion = (
            [self.start] + [self.stops[v] for v in best.simulation.visits] if best else self.base
        )
        current, quality = self.base, (-1, 0)
        for iteration in range(10_000):
            if time.perf_counter() >= deadline or (best and best.quality[0] >= ceiling):
                break
            restart = iteration % 11 == 0
            route = (
                self.base if restart else self._remove(champion if rng.random() < 0.30 else current)
            )
            weight = rng.choice([0.2, 0.5, 0.95, 1.4])
            order = sorted(
                self.jobs,
                key=lambda i: -self.jobs[i].reward_units * (0.15 + rng.random()) ** weight,
            )
            if preferred and iteration % 4 != 3:
                if shuffle and restart:
                    rng.shuffle(preferred)
                else:
                    preferred = [i for i in order if i in target]
                order = preferred + [i for i in order if i not in target]
            route, candidate = self._fill(route, order, deadline)
            if candidate >= quality or restart or rng.random() < 0.08:
                current, quality = route, candidate
            if not best or candidate > best.quality:
                verified = self._verify(route)
                if verified:
                    best, champion = verified, route
        return best
