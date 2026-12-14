"""Command-line interface for scanning, proving routes, and live replanning."""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
from pathlib import Path

from eve_courier_optimizer.domain import (
    CollateralMode,
    ThreatCategory,
    parse_human_isk,
)
from eve_courier_optimizer.eve.contract_scan import (
    DEFAULT_CONTRACT_SCAN_WORKERS,
    MAX_CONTRACT_SCAN_WORKERS,
)
from eve_courier_optimizer.eve.esi import default_cache_path
from eve_courier_optimizer.eve.zkill import (
    DEFAULT_THREAT_WINDOW_SECONDS,
    default_zkill_cache_path,
)
from eve_courier_optimizer.web.workspace import default_workspace_path


def _positive_decimal(value: str) -> Decimal:
    parsed = _nonnegative_decimal(value)
    if parsed == 0:
        raise argparse.ArgumentTypeError("value must be positive")
    return parsed


def _nonnegative_decimal(value: str) -> Decimal:
    try:
        parsed = Decimal(value)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError("value must be a number") from error
    if not parsed.is_finite() or parsed < 0:
        raise argparse.ArgumentTypeError("value must be a non-negative finite number")
    return parsed


def _human_isk(value: str) -> Decimal:
    try:
        return parse_human_isk(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _positive_int(value: str) -> int:
    parsed = _nonnegative_int(value)
    if parsed == 0:
        raise argparse.ArgumentTypeError("value must be positive")
    return parsed


def _nonnegative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("value must be an integer") from error
    if parsed < 0:
        raise argparse.ArgumentTypeError("value must be non-negative")
    return parsed


def _add_planning_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--planning-time",
        default="snapshot",
        help="snapshot for reproducible replay, now for departure, or ISO timestamp",
    )
    parser.add_argument("--start", required=True, help="start solar-system ID or exact name")
    parser.add_argument("--cargo-m3", type=_nonnegative_decimal, required=True)
    parser.add_argument(
        "--collateral-isk",
        type=_human_isk,
        required=True,
        help="collateral limit in ISK; K/M/B suffixes are accepted (for example 1.5B)",
    )
    parser.add_argument("--hours", type=_positive_decimal, required=True)
    parser.add_argument(
        "--collateral-mode",
        choices=[mode.value for mode in CollateralMode],
        default=CollateralMode.LOCKED.value,
    )
    parser.add_argument(
        "--avoid-threat",
        action="append",
        choices=[category.value for category in ThreatCategory],
        default=[],
        help="avoid systems matching this gate-focused zKill category (repeatable)",
    )
    parser.add_argument(
        "--threat-min-events",
        type=_positive_int,
        default=1,
        help="matching gate events required before a system is avoided (default: 1)",
    )
    parser.add_argument(
        "--security",
        choices=["highsec", "lowsec", "nullsec", "high+low", "high+null", "low+null", "any"],
        default="highsec",
    )
    parser.add_argument("--avoid-system", action="append", default=[])
    parser.add_argument(
        "--require-system",
        action="append",
        default=[],
        help="system ID or exact name that the route must visit; repeat as needed",
    )
    parser.add_argument(
        "--loop",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="require the route to return to its start (default: enabled)",
    )
    parser.add_argument(
        "--finish",
        help="required final system ID or exact name; use with --no-loop",
    )
    parser.add_argument(
        "--max-simultaneous-contracts",
        type=_nonnegative_int,
        help="maximum picked-but-undelivered courier contracts at once",
    )
    parser.add_argument(
        "--gank-ship-kill-threshold",
        type=_positive_int,
        help=(
            "optional activity proxy: avoid systems at/above this ESI ship-kill count; "
            "aggregate kills are not a suicide-gank classification"
        ),
    )
    parser.add_argument("--seconds-per-jump", type=int, default=60)
    parser.add_argument("--service-seconds", type=int, default=30)
    parser.add_argument(
        "--max-candidates",
        type=int,
        help="heuristic cap; using it makes the global proof scope explicitly truncated",
    )


def _add_solver_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--time-limit",
        type=float,
        default=300.0,
        help="Total optimization allowance in seconds; excludes snapshot/graph preparation",
    )
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--solver-log", action="store_true")
    parser.add_argument("--require-optimal", action="store_true")
    parser.add_argument("--require-global-optimal", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="eve-courier", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("sde-info", help="show bundled CCP route-data build")

    scan = subparsers.add_parser("scan", help="scan public courier contracts via ESI")
    scan.add_argument("--region", action="append", required=True, help="region ID or exact name")
    scan.add_argument("--output", type=Path, required=True)
    scan.add_argument("--cache", type=Path, default=default_cache_path())
    scan.add_argument(
        "--threat-intel",
        action="store_true",
        help="capture gate-focused zKill intel",
    )
    scan.add_argument("--zkill-cache", type=Path, default=default_zkill_cache_path())
    scan.add_argument(
        "--threat-region",
        action="append",
        default=[],
        help=(
            "optional zKill-only transit region ID/name; repeat as needed. If omitted, threat "
            "intel uses the contract regions. The web UI computes this scope automatically"
        ),
    )
    scan.add_argument(
        "--threat-window-hours",
        type=_positive_int,
        default=DEFAULT_THREAT_WINDOW_SECONDS // 3_600,
    )
    scan.add_argument("--gate-radius-km", type=_positive_int, default=250)
    scan.add_argument(
        "--scan-workers",
        type=_positive_int,
        choices=range(1, MAX_CONTRACT_SCAN_WORKERS + 1),
        default=DEFAULT_CONTRACT_SCAN_WORKERS,
        metavar=f"1-{MAX_CONTRACT_SCAN_WORKERS}",
        help="concurrent ESI contract regions; pagination within each region remains sequential",
    )

    rank = subparsers.add_parser("rank", help="rank individual couriers by reward per travel hour")
    rank.add_argument("--snapshot", type=Path, required=True)
    rank.add_argument("--limit", type=int, default=20)
    _add_planning_arguments(rank)

    solve = subparsers.add_parser("solve", help="exact interleaved pickup/dropoff optimization")
    _add_planning_arguments(solve)

    replan = subparsers.add_parser("replan", help="solve again with mandatory live commitments")
    replan.add_argument("--state", type=Path, required=True)
    replan.add_argument("--max-candidates", type=int)
    replan.add_argument(
        "--planning-time", default="snapshot", help="snapshot, now, or ISO timestamp"
    )
    for command in (solve, replan):
        command.add_argument("--snapshot", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
        command.add_argument("--state-output", type=Path)
        _add_solver_arguments(command)

    advance = subparsers.add_parser(
        "advance",
        help="record a real pickup, delivery, or required route-system visit",
    )
    advance.add_argument("--state", type=Path, required=True)
    advance.add_argument("--snapshot", type=Path)
    advance.add_argument(
        "--action",
        choices=["pickup", "delivery", "route-system"],
        required=True,
    )
    advance.add_argument("--contract-id", type=int)
    advance.add_argument("--system", help="system ID or exact name for route-system")
    advance.add_argument("--at", default="now", help="ISO timestamp or 'now'")
    advance.add_argument("--output", type=Path, required=True)

    extend = subparsers.add_parser(
        "extend", help="extend planning time without dropping commitments"
    )
    extend.add_argument("--state", type=Path, required=True)
    extend.add_argument("--minutes", type=_positive_int, required=True)
    extend.add_argument("--at", default="now", help="ISO timestamp or now")
    extend.add_argument("--output", type=Path, required=True)

    web = subparsers.add_parser("web", help="launch the loopback-only localhost control deck")
    web.add_argument("--port", type=int, default=8765, help="localhost port (default: 8765)")
    web.add_argument(
        "--workspace",
        type=Path,
        default=default_workspace_path(),
        help="directory for the cached snapshot, plan and live execution state",
    )
    web.add_argument(
        "--no-browser",
        action="store_true",
        help="start the server without opening the default browser",
    )
    return parser
