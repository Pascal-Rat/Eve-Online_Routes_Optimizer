"""Translate CLI arguments into application calls and format the results."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from eve_courier_optimizer.application.file_lock import directory_write_lock
from eve_courier_optimizer.application.plan_file import write_solve_result
from eve_courier_optimizer.application.planner import CourierPlanner
from eve_courier_optimizer.application.trip_file import read_trip, write_trip
from eve_courier_optimizer.domain import (
    CollateralMode,
    ContractSnapshot,
    PlanningConstraints,
    ProofStatus,
    SecurityBand,
    SecurityPolicy,
    ThreatCategory,
    TravelTimeModel,
    cargo_capacity_to_units,
    isk_to_units,
    isk_units_to_decimal,
)
from eve_courier_optimizer.eve.esi import EsiClient
from eve_courier_optimizer.eve.http import ResponseCache
from eve_courier_optimizer.eve.snapshot_file import read_snapshot, write_snapshot
from eve_courier_optimizer.eve.zkill import ZkillClient
from eve_courier_optimizer.routing.security import observed_security_policy
from eve_courier_optimizer.routing.universe import UniverseGraph, load_bundled_graph
from eve_courier_optimizer.web.server import run_local_web_ui

from .arguments import build_parser

if TYPE_CHECKING:
    from eve_courier_optimizer.optimization import SolverConfig


def _hours_to_seconds(value: Decimal) -> int:
    return int((value * 3600).to_integral_value(rounding=ROUND_FLOOR))


def _parse_time(value: str) -> datetime:
    if value.lower() == "now":
        return datetime.now(UTC)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(UTC)


def _security_policy(
    graph: UniverseGraph,
    arguments: argparse.Namespace,
    snapshot: ContractSnapshot,
) -> SecurityPolicy:
    """Translate CLI security and threat options into one auditable route policy."""

    allowed_bands_by_option = {
        "highsec": frozenset({SecurityBand.HIGH}),
        "lowsec": frozenset({SecurityBand.LOW}),
        "nullsec": frozenset({SecurityBand.NULL}),
        "high+low": frozenset({SecurityBand.HIGH, SecurityBand.LOW}),
        "high+null": frozenset({SecurityBand.HIGH, SecurityBand.NULL}),
        "low+null": frozenset({SecurityBand.LOW, SecurityBand.NULL}),
        "any": frozenset(SecurityBand),
    }
    manually_avoided_system_ids = frozenset(
        graph.resolve_system(item) for item in arguments.avoid_system
    )
    return observed_security_policy(
        snapshot,
        minimum_security=None,
        allowed_bands=allowed_bands_by_option[arguments.security],
        avoided_system_ids=manually_avoided_system_ids,
        activity_threshold=arguments.gank_ship_kill_threshold,
        threat_categories=frozenset(ThreatCategory(value) for value in arguments.avoid_threat),
        threat_min_events=arguments.threat_min_events,
        exempt_system_ids=frozenset({graph.resolve_system(arguments.start)}),
    )


def _constraints(
    graph: UniverseGraph,
    arguments: argparse.Namespace,
    snapshot: ContractSnapshot,
) -> PlanningConstraints:
    return PlanningConstraints(
        start_system_id=graph.resolve_system(arguments.start),
        cargo_capacity_units=cargo_capacity_to_units(arguments.cargo_m3),
        collateral_budget_units=isk_to_units(arguments.collateral_isk),
        horizon_seconds=_hours_to_seconds(arguments.hours),
        snapshot_time=(
            snapshot.fetched_at
            if arguments.planning_time == "snapshot"
            else _parse_time(arguments.planning_time)
        ),
        collateral_mode=CollateralMode(arguments.collateral_mode),
        travel=TravelTimeModel(
            seconds_per_jump=arguments.seconds_per_jump,
            service_seconds=arguments.service_seconds,
        ),
        security=_security_policy(graph, arguments, snapshot),
        return_to_start=arguments.loop,
        required_system_ids=frozenset(
            graph.resolve_system(value) for value in arguments.require_system
        ),
        finish_system_id=(
            graph.resolve_system(arguments.finish) if arguments.finish is not None else None
        ),
        max_simultaneous_contracts=arguments.max_simultaneous_contracts,
    )


def _solver_config(arguments: argparse.Namespace) -> SolverConfig:
    from eve_courier_optimizer.optimization import SolverConfig

    return SolverConfig(
        max_time_seconds=arguments.time_limit,
        num_workers=arguments.workers,
        log_search_progress=arguments.solver_log,
    )


def _run_scan(arguments: argparse.Namespace, graph: UniverseGraph) -> int:
    region_ids = tuple(graph.resolve_region(value) for value in arguments.region)
    threat_region_ids = (
        tuple(graph.resolve_region(value) for value in arguments.threat_region)
        if arguments.threat_region
        else None
    )
    cache = ResponseCache(arguments.cache)
    client = EsiClient(cache=cache)
    zkill = ZkillClient(cache=ResponseCache(arguments.zkill_cache))
    snapshot = CourierPlanner(graph, client, zkill).scan(
        region_ids,
        include_threat_intel=arguments.threat_intel,
        threat_window_seconds=arguments.threat_window_hours * 3_600,
        threat_gate_radius_m=arguments.gate_radius_km * 1_000,
        threat_region_ids=threat_region_ids,
        contract_workers=arguments.scan_workers,
    )
    write_snapshot(arguments.output, snapshot)
    print(
        f"snapshot: {len(snapshot.contracts)} public couriers across {len(snapshot.region_ids)} "
        f"region(s), SDE {snapshot.sde_build_number} -> {arguments.output}"
    )
    return 0


def _run_rank(arguments: argparse.Namespace, graph: UniverseGraph) -> int:
    snapshot = read_snapshot(arguments.snapshot)
    constraints = _constraints(graph, arguments, snapshot)
    pool = CourierPlanner(graph).rank(
        snapshot, constraints, max_candidates=arguments.max_candidates
    )
    print("contract_id reward_ISK solo_jumps solo_minutes ISK/hour reward/collateral")
    for score in pool.rank_contracts()[: arguments.limit]:
        contract = score.contract
        print(
            f"{contract.contract_id} "
            f"{isk_units_to_decimal(contract.reward_units)} "
            f"{score.solo_jumps} {score.solo_seconds / 60:.1f} "
            f"{score.reward_per_hour_isk:.0f} {score.reward_to_collateral:.5f}"
        )
    print(
        f"eligible={pool.scope.eligible_contracts} "
        f"policy_exclusions={dict(pool.scope.policy_exclusions)} "
        f"safe_reductions={dict(pool.scope.safe_reductions)}"
    )
    return 0


def _proof_exit(arguments: argparse.Namespace, status: ProofStatus, untruncated: bool) -> int:
    if arguments.require_global_optimal and not (
        status is ProofStatus.PROVEN_OPTIMAL and untruncated
    ):
        return 3
    if arguments.require_optimal and status is not ProofStatus.PROVEN_OPTIMAL:
        return 2
    return 0


def _run_plan(arguments: argparse.Namespace, graph: UniverseGraph) -> int:
    snapshot = read_snapshot(arguments.snapshot)
    planner = CourierPlanner(graph)
    config = _solver_config(arguments)
    state = read_trip(arguments.state) if arguments.command == "replan" else None
    if state is None:
        plan = planner.solve(
            snapshot,
            _constraints(graph, arguments, snapshot),
            max_candidates=arguments.max_candidates,
            solver_config=config,
        )
    else:
        plan = planner.replan(
            snapshot,
            state,
            at=None
            if arguments.planning_time == "snapshot"
            else _parse_time(arguments.planning_time),
            max_candidates=arguments.max_candidates,
            solver_config=config,
        )
    cert = plan.result.certificate
    write_solve_result(arguments.output, plan.result, plan.problem)
    if arguments.state_output is not None and cert.feasibility_verified:
        departure = (
            _parse_time("now")
            if arguments.planning_time == "now"
            else plan.problem.constraints.snapshot_time
        )
        write_trip(arguments.state_output, planner.apply_plan(plan, at=departure, previous=state))
    print(f"plan: {cert.status.value} -> {arguments.output}")
    if cert.objective_units is not None and cert.best_bound_units is not None:
        print(
            f"reward={isk_units_to_decimal(cert.objective_units)} ISK "
            f"bound={isk_units_to_decimal(cert.best_bound_units)} ISK "
            f"gap={cert.relative_gap or 0:.6%} scope_untruncated={cert.scope_untruncated}"
        )
    return _proof_exit(arguments, cert.status, cert.scope_untruncated)


def _run_advance(arguments: argparse.Namespace, graph: UniverseGraph) -> int:
    state = read_trip(arguments.state)
    at = _parse_time(arguments.at)
    if arguments.action == "pickup":
        if arguments.contract_id is None:
            raise ValueError("pickup requires --contract-id")
        snapshot = read_snapshot(arguments.snapshot) if arguments.snapshot is not None else None
        updated = state.pick_up(snapshot, graph, arguments.contract_id, at)
        subject = str(arguments.contract_id)
    elif arguments.action == "delivery":
        if arguments.contract_id is None:
            raise ValueError("delivery requires --contract-id")
        updated = state.deliver(arguments.contract_id, at)
        subject = str(arguments.contract_id)
    else:
        if arguments.system is None:
            raise ValueError("route-system requires --system")
        system_id = graph.resolve_system(arguments.system)
        updated = state.reach_system(system_id, at)
        subject = graph.systems[system_id].name
    write_trip(arguments.output, updated)
    print(
        f"state: recorded {arguments.action} at {subject}; "
        f"active={len(updated.active_shipments)} -> {arguments.output}"
    )
    return 0


@contextmanager
def _lock_artifacts(arguments: argparse.Namespace) -> Generator[None]:
    """Lock directories in a stable order and protect the web workspace."""
    paths = {
        value.resolve()
        for key in ("snapshot", "state", "output", "state_output")
        if isinstance(value := getattr(arguments, key, None), Path)
    }
    with ExitStack() as locks:
        for directory in sorted({path.parent for path in paths}):
            locks.enter_context(directory_write_lock(directory))
        managed_names = {"workspace.json", "snapshot.json", "plan.json", "execution.json"}
        for path in paths:
            if path.name in managed_names and (path.parent / "workspace.json").exists():
                raise ValueError(
                    "these files belong to the web workspace; download an artifact to a "
                    "separate directory before using standalone CLI commands"
                )
        yield


def _dispatch(arguments: argparse.Namespace, graph: UniverseGraph) -> int:
    if arguments.command == "sde-info":
        print(
            f"SDE build {graph.metadata.build_number}, "
            f"released {graph.metadata.release_date}; "
            f"{len(graph.systems)} systems, {len(graph.station_systems)} NPC stations"
        )
        return 0
    if arguments.command == "scan":
        return _run_scan(arguments, graph)
    if arguments.command == "rank":
        return _run_rank(arguments, graph)
    if arguments.command in {"solve", "replan"}:
        return _run_plan(arguments, graph)
    if arguments.command == "advance":
        return _run_advance(arguments, graph)
    if arguments.command == "extend":
        state = read_trip(arguments.state).extend_horizon(
            additional_seconds=arguments.minutes * 60, at=_parse_time(arguments.at)
        )
        write_trip(arguments.output, state)
        print(f"planning horizon extended to {state.session_deadline.isoformat()}")
        return 0
    if arguments.command == "web":
        return run_local_web_ui(
            graph,
            port=arguments.port,
            workspace=arguments.workspace,
            open_browser=not arguments.no_browser,
        )
    raise AssertionError(f"unknown handler {arguments.command}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    try:
        graph = load_bundled_graph()
        with _lock_artifacts(arguments):
            return _dispatch(arguments, graph)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
