"""Find jobs that cannot share a route and forbid their joint selection."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import TYPE_CHECKING

from eve_courier_optimizer.domain import CollateralMode, RoutableContract
from eve_courier_optimizer.routing.route_problem import RouteProblem

if TYPE_CHECKING:
    from ortools.sat.python import cp_model


@dataclass(frozen=True, slots=True)
class SelectionCuts:
    """Redundant incompatibility constraints expressed only over contract selection."""

    pairs: tuple[tuple[int, int], ...]
    cliques: tuple[tuple[int, ...], ...]


def add_selection_cuts(
    model: cp_model.CpModel,
    selected: dict[int, cp_model.IntVar],
    cuts: SelectionCuts,
) -> None:
    covered_pairs = {
        tuple(sorted(pair)) for clique in cuts.cliques for pair in combinations(clique, 2)
    }
    for clique in cuts.cliques:
        model.add(sum(selected[contract_id] for contract_id in clique) <= 1)
    for first, second in cuts.pairs:
        if (first, second) not in covered_pairs:
            model.add(selected[first] + selected[second] <= 1)


def _pair_minimum_seconds(
    problem: RouteProblem,
    first: RoutableContract,
    second: RoutableContract,
) -> int | None:
    """Optimistic resource/deadline-feasible duration for exactly two contracts.

    Removing other actions and shortcutting travel cannot delay a pickup or increase the time
    between its pickup and delivery. Thus both absolute and rolling deadlines survive projection
    onto these four events. Required waypoints and active shipments are safely omitted here.
    """

    constraints = problem.constraints
    contracts = (first, second)
    # Event indexes are first pickup/delivery (0/1) and second pickup/delivery (2/3). These are
    # the six possible orders that preserve pickup-before-delivery for both contracts.
    valid_event_orders = (
        (0, 1, 2, 3),
        (0, 2, 1, 3),
        (0, 2, 3, 1),
        (2, 3, 0, 1),
        (2, 0, 3, 1),
        (2, 0, 1, 3),
    )
    minimum_route_seconds: int | None = None
    for event_order in valid_event_orders:
        current_system_id = constraints.start_system_id
        elapsed = 0
        pickup_times: dict[int, int] = {}
        cargo_load_units = 0
        active_contract_count = 0
        locked_collateral_units = 0
        is_feasible = True
        for event_index in event_order:
            contract = contracts[event_index // 2]
            is_pickup = event_index % 2 == 0
            if is_pickup:
                cargo_load_units += contract.volume_units
                active_contract_count += 1
                if constraints.collateral_mode is CollateralMode.ROLLING:
                    locked_collateral_units += contract.collateral_units
                target_system_id = contract.origin_system_id
            else:
                cargo_load_units -= contract.volume_units
                active_contract_count -= 1
                if constraints.collateral_mode is CollateralMode.ROLLING:
                    locked_collateral_units -= contract.collateral_units
                target_system_id = contract.destination_system_id
            if cargo_load_units > constraints.cargo_capacity_units:
                is_feasible = False
                break
            if (
                constraints.max_simultaneous_contracts is not None
                and active_contract_count > constraints.max_simultaneous_contracts
            ):
                is_feasible = False
                break
            if locked_collateral_units > constraints.collateral_budget_units:
                is_feasible = False
                break
            leg_jump_count = problem.jump_matrix.get((current_system_id, target_system_id))
            if leg_jump_count is None:
                is_feasible = False
                break
            arrival = elapsed + leg_jump_count * constraints.travel.seconds_per_jump
            elapsed = arrival + constraints.travel.service_seconds
            if is_pickup:
                pickup_times[event_index // 2] = arrival
                if (
                    constraints.collateral_mode is CollateralMode.ROLLING
                    and arrival > contract.last_pickup_second(constraints.snapshot_time)
                ):
                    is_feasible = False
                    break
            else:
                deadline = contract.delivery_window_seconds
                if constraints.collateral_mode is CollateralMode.ROLLING:
                    deadline += pickup_times[event_index // 2]
                if elapsed > deadline:
                    is_feasible = False
                    break
            current_system_id = target_system_id
        terminal_system_id = constraints.terminal_system_id
        if is_feasible and terminal_system_id is not None:
            finish_jump_count = problem.jump_matrix.get((current_system_id, terminal_system_id))
            if finish_jump_count is None:
                is_feasible = False
            else:
                elapsed += finish_jump_count * constraints.travel.seconds_per_jump
        if is_feasible:
            minimum_route_seconds = (
                elapsed if minimum_route_seconds is None else min(minimum_route_seconds, elapsed)
            )
    return minimum_route_seconds


def _greedy_cliques(
    contract_ids: tuple[int, ...],
    pairs: tuple[tuple[int, int], ...],
) -> tuple[tuple[int, ...], ...]:
    """Find deterministic valid cliques without an exponential maximal-clique search."""

    adjacent: dict[int, set[int]] = {contract_id: set() for contract_id in contract_ids}
    for first, second in pairs:
        adjacent[first].add(second)
        adjacent[second].add(first)
    ordered = sorted(
        contract_ids, key=lambda contract_id: (-len(adjacent[contract_id]), contract_id)
    )
    found: set[tuple[int, ...]] = set()
    for seed in ordered:
        candidate_clique = [seed]
        candidates = sorted(
            adjacent[seed], key=lambda contract_id: (-len(adjacent[contract_id]), contract_id)
        )
        for candidate in candidates:
            if all(candidate in adjacent[member] for member in candidate_clique):
                candidate_clique.append(candidate)
        if len(candidate_clique) >= 3:
            found.add(tuple(sorted(candidate_clique)))
    maximal: list[tuple[int, ...]] = []
    for found_clique in sorted(found, key=lambda item: (-len(item), item)):
        members = set(found_clique)
        if not any(members <= set(existing) for existing in maximal):
            maximal.append(found_clique)
    return tuple(maximal)


def build_selection_cuts(problem: RouteProblem) -> SelectionCuts:
    """Derive pair and clique incompatibilities from optimistic necessary conditions."""

    constraints = problem.constraints
    available = constraints.collateral_budget_units - problem.initial_collateral_units
    locked = constraints.collateral_mode is CollateralMode.LOCKED
    conflicts: list[tuple[int, int]] = []
    for first, second in combinations(problem.contracts, 2):
        if locked and first.collateral_units + second.collateral_units > available:
            conflicts.append((first.contract_id, second.contract_id))
            continue
        minimum = _pair_minimum_seconds(problem, first, second)
        if minimum is None or minimum > constraints.horizon_seconds:
            conflicts.append((first.contract_id, second.contract_id))
    pairs = tuple(conflicts)
    ids = tuple(j.contract_id for j in problem.contracts)
    return SelectionCuts(pairs, _greedy_cliques(ids, pairs))
