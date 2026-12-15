"""Shared collateral limits and lower bounds on travel needed to carry the load."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ortools.sat.python import cp_model

from eve_courier_optimizer.domain import CollateralMode, RoutableContract
from eve_courier_optimizer.routing.route_problem import RouteProblem


def add_locked_collateral(
    model: cp_model.CpModel,
    problem: RouteProblem,
    selected: dict[int, cp_model.IntVar],
) -> None:
    model.add(
        problem.initial_collateral_units
        + sum(job.collateral_units * selected[job.contract_id] for job in problem.contracts)
        <= problem.constraints.collateral_budget_units
    )


@dataclass(frozen=True, slots=True)
class _ResourceWorkSpec:
    capacity: int
    resource: str
    threshold: int | None = None

    def load(self, job: RoutableContract) -> int:
        if self.resource == "volume":
            return self.demand(job.volume_units)
        if self.resource == "collateral":
            return self.demand(job.collateral_units)
        return 1

    def demand(self, value: int) -> int:
        return value if self.threshold is None else int(value > self.threshold)


class _LiftedResourceWorkSpec(_ResourceWorkSpec):
    """Integer form of the dual-feasible U(epsilon) packing transform.

    For 0 < t <= C/2, discard loads below t and raise loads above C-t to C. A feasible
    packing with a raised load has only discarded companions; without one, every transformed
    load is at most its original size. Thus transformed co-carried demand still never exceeds C.
    Strict inequalities preserve exact-fit packings at both boundaries.
    """

    def demand(self, value: int) -> int:
        assert self.threshold is not None
        if value < self.threshold:
            return 0
        return self.capacity if value > self.capacity - self.threshold else value


@dataclass(frozen=True, slots=True)
class ResourceCrossings:
    """Integer crossing counts for one distance potential, including complete route hints."""

    potential: dict[int, int]
    layers: tuple[tuple[int, cp_model.IntVar, cp_model.IntVar], ...]

    def hint(self, model: cp_model.CpModel, system_order: tuple[int, ...]) -> None:
        for level, outward, inward in self.layers:
            sides = tuple(self.potential[system] >= level for system in system_order)
            model.add_hint(
                outward, sum(not a and b for a, b in zip(sides, sides[1:], strict=False))
            )
            model.add_hint(inward, sum(a and not b for a, b in zip(sides, sides[1:], strict=False)))


def add_resource_crossing_bounds(
    model: cp_model.CpModel,
    problem: RouteProblem,
    selected: dict[int, cp_model.IntVar],
) -> tuple[ResourceCrossings, ...]:
    """Count whole capacity-limited trips across distance layers of a symmetric metric.

    Each parcel whose endpoints lie on opposite sides must cross while carried. For each
    resource, demand <= capacity * integer crossings. Outward minus inward crossings equals
    the terminal-side change (or either possible terminal side for a free finish). A shortest
    distance potential changes by at most one per jump, so the sum of crossings over disjoint
    layers cannot exceed actual travel. Different potentials each bound that same travel;
    their bounds must never be added together or charged against the shorter tour circuit.

    Consecutive layers with no endpoint between them have identical required demand and
    terminal balance. Their common minimum crossing count may be weighted by their width.
    Start/terminal potentials are structural choices independent of benchmark identities.
    """
    c = problem.constraints
    if any(d != problem.jump_matrix.get((b, a)) for (a, b), d in problem.jump_matrix.items()):
        return ()
    resources = _transport_demands(problem)
    systems = {c.start_system_id, *c.required_system_ids}
    for _, shipments in resources:
        for _, _, source, destination in shipments:
            systems.update((source, destination))
    if not resources:
        return ()
    if c.terminal_system_id is not None:
        systems.add(c.terminal_system_id)
    service = c.travel.service_seconds * (
        problem.mandatory_action_count + 2 * sum(selected.values())
    )
    max_crossings = c.horizon_seconds // c.travel.seconds_per_jump
    result: list[ResourceCrossings] = []
    pivots = {c.start_system_id}
    if c.terminal_system_id is not None:
        pivots.add(c.terminal_system_id)
    for pivot in sorted(pivots):
        distances = {s: problem.jump_matrix.get((pivot, s)) for s in systems}
        if any(distance is None for distance in distances.values()):
            continue
        potential = {s: d for s, d in distances.items() if d is not None}
        levels = sorted(set(potential.values()))
        expression_magnitude = (
            2 * (levels[-1] - levels[0]) * max_crossings * c.travel.seconds_per_jump
            + c.travel.service_seconds * (problem.mandatory_action_count + 2 * len(selected))
            + c.horizon_seconds
        )
        if expression_magnitude >= 2**62:
            continue
        layers: list[tuple[int, cp_model.IntVar, cp_model.IntVar]] = []
        travel_terms: list[cp_model.LinearExpr] = []
        for low, high in zip(levels, levels[1:], strict=False):
            outward = model.new_int_var(0, max_crossings, f"cross_out_{pivot}_{high}")
            inward = model.new_int_var(0, max_crossings, f"cross_in_{pivot}_{high}")
            layers.append((high, outward, inward))
            travel_terms.append((high - low) * (outward + inward))
            start_side = int(potential[c.start_system_id] >= high)
            if c.terminal_system_id is not None:
                model.add(
                    outward - inward == int(potential[c.terminal_system_id] >= high) - start_side
                )
            else:
                model.add(outward - inward >= -start_side)
                model.add(outward - inward <= 1 - start_side)
            seen: set[tuple[bool, int, tuple[tuple[int | None, int], ...]]] = set()
            for capacity, resource_shipments in resources:
                for source_side, crossings in ((False, outward), (True, inward)):
                    demand = tuple(
                        (cid, value)
                        for cid, value, source, destination in resource_shipments
                        if value
                        and (potential[source] >= high) == source_side
                        and (potential[destination] >= high) != source_side
                    )
                    divisor = math.gcd(capacity, *(value for _, value in demand))
                    scaled_capacity = capacity // divisor
                    signature = (
                        source_side,
                        scaled_capacity,
                        tuple((cid, v // divisor) for cid, v in demand),
                    )
                    if not demand or signature in seen:
                        continue
                    seen.add(signature)
                    # Optional strengthening must not overflow an otherwise valid model.
                    if (
                        sum(v // divisor for _, v in demand) + scaled_capacity * max_crossings
                        >= 2**62
                    ):
                        continue
                    model.add(
                        sum(
                            v // divisor * (1 if cid is None else selected[cid])
                            for cid, v in demand
                        )
                        <= scaled_capacity * crossings
                    )
        if layers:
            model.add(c.travel.seconds_per_jump * sum(travel_terms) + service <= c.horizon_seconds)
            result.append(ResourceCrossings(potential, tuple(layers)))
    return tuple(result)


def _resource_work_specs(problem: RouteProblem) -> list[_ResourceWorkSpec]:
    c = problem.constraints
    resources = [(c.cargo_capacity_units, "volume")]
    if c.max_simultaneous_contracts is not None:
        resources.append((c.max_simultaneous_contracts, "parcels"))
    if c.collateral_mode is CollateralMode.ROLLING:
        resources.append((c.collateral_budget_units, "collateral"))
    capacity_specs = [_ResourceWorkSpec(capacity, resource) for capacity, resource in resources]
    # At most k items larger than C/(k+1) fit simultaneously. Their count is another
    # valid transport resource, capturing indivisible parcels that fractional volume misses.
    capacity_specs.extend(
        _ResourceWorkSpec(k, resource, capacity // (k + 1))
        for capacity, resource in resources
        if capacity > 0 and resource != "parcels"
        for k in (1, 2, 3)
    )
    capacity_specs.extend(
        _LiftedResourceWorkSpec(capacity, resource, capacity // k)
        for capacity, resource in resources
        if resource != "parcels"
        for k in (2, 3, 4)
        if capacity // k > 0
    )
    return capacity_specs


# Optional contract ID (None means mandatory), demand, origin and destination.
type _Shipment = tuple[int | None, int, int, int]


def _transport_demands(problem: RouteProblem) -> list[tuple[int, list[_Shipment]]]:
    """Crossing counts and distance bounds must charge the same loads over the same legs."""
    resources: list[tuple[int, list[_Shipment]]] = []
    for spec in _resource_work_specs(problem):
        if spec.capacity <= 0:
            continue
        shipments: list[_Shipment] = [
            (j.contract_id, spec.load(j), j.origin_system_id, j.destination_system_id)
            for j in problem.contracts
        ]
        for active in problem.active_shipments:
            item = active.contract
            # Collateral is reserved from departure even before a mandatory pickup.
            origin = (
                problem.constraints.start_system_id
                if active.picked or spec.resource == "collateral"
                else item.origin_system_id
            )
            shipments.append((None, spec.load(item), origin, item.destination_system_id))
        resources.append((spec.capacity, shipments))
    return resources


def add_resource_work_bounds(
    model: cp_model.CpModel,
    problem: RouteProblem,
    selected: dict[int, cp_model.IntVar],
) -> int:
    """Bound transport work by capacity and available travel, without fixing a route.

    For any 1-Lipschitz potential f, an item from p to d needs at least max(f(d)-f(p), 0)
    positive progress. At every instant the total carried resource is at most C. For a fixed
    terminal, positive progress of the whole route is at most (travel + f(end)-f(start))/2.
    This gives a necessary selection inequality even when the system tour model shortcuts revisits.
    Crucially we use the AVAILABLE travel budget, not the tour model's shorter selected circuit.
    """
    c = problem.constraints
    service = c.travel.service_seconds
    jump_seconds = c.travel.seconds_per_jump
    mandatory_service = problem.mandatory_action_count * service
    symmetric_metric = all(
        distance == problem.jump_matrix.get((destination, source))
        for (source, destination), distance in problem.jump_matrix.items()
    )
    pivots = sorted(
        {c.start_system_id}
        | {
            endpoint
            for item in problem.contracts
            for endpoint in (item.origin_system_id, item.destination_system_id)
        }
    )
    count = 0
    seen: set[tuple[tuple[int, ...], int]] = set()
    ids = tuple(selected)
    for capacity, shipments in _transport_demands(problem):
        divisor = math.gcd(capacity, *(row[1] for row in shipments))
        scaled_capacity = capacity // divisor
        # Direct metric transport work also applies to fully open routes.
        distances: list[tuple[int, int, list[int | None]]] = [
            (1, 0, [problem.jump_matrix.get((s, d)) for _, _, s, d in shipments])
        ]
        if c.terminal_system_id is not None and symmetric_metric:
            for pivot in pivots:
                start = problem.jump_matrix.get((pivot, c.start_system_id))
                finish = problem.jump_matrix.get((pivot, c.terminal_system_id))
                values = [
                    (problem.jump_matrix.get((pivot, s)), problem.jump_matrix.get((pivot, d)))
                    for _, _, s, d in shipments
                ]
                if (
                    start is None
                    or finish is None
                    or any(s is None or d is None for s, d in values)
                ):
                    continue
                for sign in (1, -1):
                    progress: list[int | None] = [
                        max(0, sign * (d - s)) for s, d in values if s is not None and d is not None
                    ]
                    distances.append((2, sign * (finish - start), progress))
        for multiplier, terminal_delta, travel in distances:
            if any(value is None for value in travel):
                continue
            coefficients = {i: 2 * service * scaled_capacity for i in ids}
            mandatory_work = 0
            for (contract_id, demand, _, _), distance in zip(shipments, travel, strict=True):
                assert distance is not None
                work = multiplier * (demand // divisor) * distance * jump_seconds
                if contract_id is None:
                    mandatory_work += work
                else:
                    coefficients[contract_id] += work
            rhs = (
                scaled_capacity
                * (c.horizon_seconds - mandatory_service + terminal_delta * jump_seconds)
                - mandatory_work
            )
            divisor_row = math.gcd(*(coefficients.values()), rhs)
            if divisor_row:
                coefficients = {i: value // divisor_row for i, value in coefficients.items()}
                rhs //= divisor_row
            signature = (tuple(coefficients[i] for i in ids), rhs)
            if signature in seen or sum(coefficients.values()) <= rhs:
                continue
            # Oversized optional strengthening must never make a valid base model overflow.
            if sum(abs(value) for value in coefficients.values()) + abs(rhs) >= 2**62:
                continue
            seen.add(signature)
            model.add(sum(coefficients[i] * selected[i] for i in ids) <= rhs)
            count += 1
    return count
