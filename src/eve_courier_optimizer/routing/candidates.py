"""Select and score eligible listings using only the legs needed for individual trips."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import inf

from eve_courier_optimizer.domain import (
    ISK_UNITS_PER_ISK,
    ActiveShipment,
    CollateralMode,
    ContractSnapshot,
    PlanningConstraints,
    ProblemScope,
    PublicCourierContract,
    RoutableContract,
    ShipmentLoad,
)
from eve_courier_optimizer.routing.security import reachable_threat_regions
from eve_courier_optimizer.routing.universe import UniverseGraph


@dataclass(frozen=True, slots=True)
class SingleContractScore:
    contract: RoutableContract
    solo_jumps: int
    solo_seconds: int
    reward_per_hour_isk: float
    reward_per_jump_isk: float
    reward_to_collateral: float


@dataclass(frozen=True, slots=True)
class CandidatePool:
    """Keep the solver input order separate from the displayed reward ranking."""

    scores: tuple[SingleContractScore, ...]
    scope: ProblemScope

    def rank_contracts(self) -> tuple[SingleContractScore, ...]:
        return rank_by_reward_rate(self.scores)


def rank_by_reward_rate(scores: tuple[SingleContractScore, ...]) -> tuple[SingleContractScore, ...]:
    return tuple(
        sorted(
            scores,
            key=lambda score: (score.reward_per_hour_isk, score.contract.reward_units),
            reverse=True,
        )
    )


def select_candidates(
    snapshot: ContractSnapshot,
    graph: UniverseGraph,
    constraints: PlanningConstraints,
    *,
    active_shipments: tuple[ActiveShipment, ...] = (),
    excluded_contract_ids: frozenset[int] = frozenset(),
    max_candidates: int | None = None,
) -> CandidatePool:
    """Apply policy and feasibility filters before any optional candidate cap."""
    _validate_problem_context(snapshot, graph, constraints, max_candidates)
    load = ShipmentLoad.from_shipments(active_shipments)
    load.check_limits(
        cargo_capacity_units=constraints.cargo_capacity_units,
        collateral_budget_units=constraints.collateral_budget_units,
        max_simultaneous_contracts=constraints.max_simultaneous_contracts,
    )

    # Keep policy decisions separate from provably impossible jobs and opt-in truncation.
    jobs, policy_exclusions, safe_reductions = _resolve_routable_contracts(
        snapshot, graph, constraints, load, excluded_contract_ids
    )
    scores = _score_feasible_contracts(jobs, graph, constraints, safe_reductions)
    heuristic_reductions: Counter[str] = Counter()
    scores = _apply_candidate_cap(scores, max_candidates, heuristic_reductions)

    scope = ProblemScope(
        snapshot_fetched_at=snapshot.fetched_at,
        snapshot_compatibility_date=snapshot.compatibility_date,
        sde_build_number=snapshot.sde_build_number,
        scanned_region_ids=snapshot.region_ids,
        public_couriers_seen=len(snapshot.contracts),
        eligible_contracts=len(scores),
        policy_exclusions=_count_tuple(policy_exclusions),
        safe_reductions=_count_tuple(safe_reductions),
        heuristic_reductions=_count_tuple(heuristic_reductions),
    )
    return CandidatePool(tuple(scores), scope)


def _count_tuple(counter: Counter[str]) -> tuple[tuple[str, int], ...]:
    return tuple(sorted(counter.items()))


def _score(
    contract: RoutableContract,
    solo_jumps: int,
    solo_seconds: int,
) -> SingleContractScore:
    reward_isk = contract.reward_units / ISK_UNITS_PER_ISK
    collateral_isk = contract.collateral_units / ISK_UNITS_PER_ISK
    return SingleContractScore(
        contract=contract,
        solo_jumps=solo_jumps,
        solo_seconds=solo_seconds,
        reward_per_hour_isk=(reward_isk * 3600.0 / solo_seconds if solo_seconds else inf),
        reward_per_jump_isk=(reward_isk / solo_jumps) if solo_jumps else inf,
        reward_to_collateral=(reward_isk / collateral_isk) if collateral_isk else inf,
    )


def _validate_threat_coverage(
    graph: UniverseGraph,
    constraints: PlanningConstraints,
) -> None:
    """Reject threat-aware proofs whose potentially traversable region envelope was not observed."""

    security = constraints.security
    if not security.threat_categories:
        return

    required = reachable_threat_regions(
        graph,
        start_system_id=constraints.start_system_id,
        security=security,
        horizon_seconds=constraints.horizon_seconds,
        seconds_per_jump=constraints.travel.seconds_per_jump,
    )
    missing = set(required) - security.threat_coverage_region_ids
    if not missing:
        return
    names = [
        graph.regions[region_id].name for region_id in sorted(missing) if region_id in graph.regions
    ]
    preview = ", ".join(names[:5])
    suffix = "…" if len(names) > 5 else ""
    raise ValueError(
        "gate-threat observation does not cover "
        f"{len(missing)} route-reachable region(s)"
        f"{f' ({preview}{suffix})' if preview else ''}; rescan threat intel for the current "
        "start, security bands, and time budget"
    )


def _validate_problem_context(
    snapshot: ContractSnapshot,
    graph: UniverseGraph,
    constraints: PlanningConstraints,
    max_candidates: int | None,
) -> None:
    """Validate snapshot compatibility and every system required by route policy."""

    if snapshot.sde_build_number != graph.metadata.build_number:
        raise ValueError(
            f"snapshot uses SDE {snapshot.sde_build_number}, loaded graph is "
            f"{graph.metadata.build_number}; refresh one of them before proving optimality"
        )
    if constraints.snapshot_time < snapshot.fetched_at:
        raise ValueError("planning time cannot predate the contract snapshot")
    if max_candidates is not None and max_candidates <= 0:
        raise ValueError("max_candidates must be positive when supplied")

    start_system = graph.systems.get(constraints.start_system_id)
    if start_system is None:
        raise ValueError(f"start system {constraints.start_system_id} is not present in the SDE")
    start_rejection_reason = constraints.security.rejection_reason(
        constraints.start_system_id,
        start_system.security_status,
    )
    if start_rejection_reason is not None:
        raise ValueError(f"start system is excluded by {start_rejection_reason.replace('_', ' ')}")

    for system_id in sorted(constraints.mandatory_system_ids(()) - {constraints.start_system_id}):
        system = graph.systems.get(system_id)
        if system is None:
            raise ValueError(f"required route system {system_id} is not present in the SDE")
        rejection_reason = constraints.security.rejection_reason(system_id, system.security_status)
        if rejection_reason is not None:
            raise ValueError(
                f"required route system {system.name} is excluded by "
                f"{rejection_reason.replace('_', ' ')}"
            )

    _validate_threat_coverage(graph, constraints)


def _listing_rejection(
    contract: PublicCourierContract,
    constraints: PlanningConstraints,
    committed_collateral: int,
) -> str | None:
    if contract.date_expired <= constraints.snapshot_time:
        return "listing_expired"
    if contract.reward_units <= 0:
        return "nonpositive_reward"
    if contract.volume_units > constraints.cargo_capacity_units:
        return "volume_exceeds_capacity"
    if contract.collateral_units > constraints.collateral_budget_units:
        return "collateral_exceeds_budget"
    if constraints.max_simultaneous_contracts == 0:
        return "simultaneous_contract_limit_zero"
    if (
        constraints.collateral_mode is CollateralMode.LOCKED
        and committed_collateral + contract.collateral_units > constraints.collateral_budget_units
    ):
        return "collateral_unavailable_at_start"

    return None


def _resolve_routable_contracts(
    snapshot: ContractSnapshot,
    graph: UniverseGraph,
    constraints: PlanningConstraints,
    load: ShipmentLoad,
    excluded_contract_ids: frozenset[int],
) -> tuple[list[RoutableContract], Counter[str], Counter[str]]:
    """Resolve station endpoints and reject impossible jobs before querying distances."""
    systems = graph.systems
    security = constraints.security
    policy_exclusions: Counter[str] = Counter()
    safe_reductions: Counter[str] = Counter()
    jobs: list[RoutableContract] = []
    for listing in snapshot.contracts:
        if listing.contract_id in excluded_contract_ids:
            # A completed courier may linger in ESI briefly. Within one execution session the
            # same contract cannot be accepted a second time, so this is a safe reduction.
            safe_reductions["completed_in_session"] += 1
            continue
        if listing.contract_id in load.contract_ids:
            # A just-accepted job may remain visible in the public snapshot while ESI caches
            # update. Its active-shipment copy is mandatory and already earns the reward once.
            safe_reductions["already_active_commitment"] += 1
            continue

        origin_system_id = graph.station_system(listing.origin_location_id)
        destination_system_id = graph.station_system(listing.destination_location_id)
        if origin_system_id is None or destination_system_id is None:
            policy_exclusions["unsupported_non_npc_station_endpoint"] += 1
            continue

        rejection_reason = security.rejection_reason(
            origin_system_id, systems[origin_system_id].security_status
        ) or security.rejection_reason(
            destination_system_id, systems[destination_system_id].security_status
        )
        if rejection_reason is not None:
            policy_exclusions[rejection_reason] += 1
            continue

        reason = _listing_rejection(listing, constraints, load.collateral_units)
        if reason is not None:
            safe_reductions[reason] += 1
            continue
        jobs.append(RoutableContract.resolve(listing, origin_system_id, destination_system_id))
    return jobs, policy_exclusions, safe_reductions


def _score_feasible_contracts(
    jobs: list[RoutableContract],
    graph: UniverseGraph,
    constraints: PlanningConstraints,
    safe_reductions: Counter[str],
) -> list[SingleContractScore]:
    """Test each job alone. A route with more stops cannot reach it any faster."""
    destinations: dict[int, set[int]] = defaultdict(set)
    for job in jobs:
        destinations[job.origin_system_id].add(job.destination_system_id)

    policy = constraints.security
    approach = graph.distances_from(constraints.start_system_id, destinations, policy)
    hauls = {
        origin: graph.distances_from(origin, targets, policy)
        for origin, targets in destinations.items()
        if origin in approach
    }
    terminal = constraints.terminal_system_id
    finish_legs = (
        graph.distances_to(terminal, {job.destination_system_id for job in jobs}, policy)
        if terminal is not None
        else None
    )
    travel = constraints.travel
    scores: list[SingleContractScore] = []
    for job in jobs:
        pickup_jumps = approach.get(job.origin_system_id)
        haul_jumps = hauls.get(job.origin_system_id, {}).get(job.destination_system_id)
        finish_jumps = finish_legs.get(job.destination_system_id) if finish_legs is not None else 0
        if pickup_jumps is None or haul_jumps is None or finish_jumps is None:
            safe_reductions["unreachable"] += 1
            continue

        pickup_at = pickup_jumps * travel.seconds_per_jump
        # The delivery clock includes service at both stations.
        transit = haul_jumps * travel.seconds_per_jump + 2 * travel.service_seconds
        delivered_at = pickup_at + transit
        finish_at = delivered_at + finish_jumps * travel.seconds_per_jump
        if finish_at > constraints.horizon_seconds:
            safe_reductions["solo_lower_bound_exceeds_horizon"] += 1
            continue
        if constraints.collateral_mode is CollateralMode.LOCKED:
            if delivered_at > job.delivery_window_seconds:
                safe_reductions["solo_lower_bound_misses_delivery_deadline"] += 1
                continue
        else:
            if pickup_at > job.last_pickup_second(constraints.snapshot_time):
                safe_reductions["solo_lower_bound_misses_listing_expiry"] += 1
                continue
            if transit > job.delivery_window_seconds:
                safe_reductions["minimum_delivery_time_misses_deadline"] += 1
                continue

        scores.append(_score(job, pickup_jumps + haul_jumps + finish_jumps, finish_at))
    return scores


def _apply_candidate_cap(
    scores: list[SingleContractScore],
    max_candidates: int | None,
    heuristic_reductions: Counter[str],
) -> list[SingleContractScore]:
    if max_candidates is None or len(scores) <= max_candidates:
        return scores
    ranked = sorted(
        scores,
        key=lambda score: (
            score.reward_per_hour_isk,
            score.contract.reward_units,
            -score.contract.contract_id,
        ),
        reverse=True,
    )
    heuristic_reductions["candidate_cap"] = len(scores) - max_candidates
    return ranked[:max_candidates]
