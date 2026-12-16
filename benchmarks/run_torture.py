"""Exercise the full optimizer on frozen observations and deterministic synthetic inputs."""

import argparse
import hashlib
import json
import math
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from statistics import median

from benchmarks import report
from benchmarks.torture.scenarios import (
    Case,
    generated_cases,
    market_cases,
    scale_cases,
    small_cases,
)
from benchmarks.torture.worker import run_cases
from eve_courier_optimizer.jsonio import json_object, json_string
from eve_courier_optimizer.optimization import SolverConfig
from eve_courier_optimizer.web.requests import read_solver_config

SUITES = ("small", "generated", "alternate", "scale", "empire", "snapshot")
PROVED = {"proven_optimal", "proven_infeasible"}


def catalog(suites: list[str], snapshot: Path | None) -> Iterator[Case]:
    if "small" in suites:
        yield from small_cases()
    if "generated" in suites:
        yield from generated_cases()
    if "alternate" in suites:
        yield from generated_cases(swap_collateral=True)
    if "scale" in suites:
        yield from scale_cases()
    if "empire" in suites:
        yield from market_cases(None)
    if "snapshot" in suites:
        if snapshot is None:
            raise ValueError("the snapshot suite requires --snapshot")
        yield from market_cases(snapshot)


def open_cases(path: Path) -> dict[str, str | None]:
    previous: dict[str, str | None] = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json_object(json.loads(line), str(path))
            if (
                json_string(row["status"], "status") not in PROVED
                or row.get("reference_status") == "timeout"
            ):
                key = json_string(row["case"], "case")
                previous[key] = (
                    json_string(row["fingerprint"], "fingerprint") if "fingerprint" in row else None
                )
    return previous


def runner_digest() -> str:
    digest = hashlib.sha256()
    root = Path(__file__).parent
    for path in (
        root.parent / "tests/support/scenarios.py",
        *sorted((root.parent / "tests/oracle").glob("*.py")),
        Path(__file__),
        root / "report.py",
        root / "run_generalization.py",
        root / "run_stress.py",
        root / "run_empire.py",
        *sorted((root / "torture").glob("*.py")),
    ):
        digest.update(path.read_bytes())
    return digest.hexdigest()


def solver_config(
    desktop: bool, seconds: float | None, workers: int | None, seed: int | None, shorten: bool
) -> SolverConfig:
    if desktop:
        body: dict[str, object] = {}
        if seconds is not None:
            body["time_limit"] = seconds
        if workers is not None:
            body["workers"] = workers
        config = read_solver_config(body)
        return config if seed is None else replace(config, random_seed=seed)
    return SolverConfig(
        max_time_seconds=1.0 if seconds is None else seconds,
        num_workers=1 if workers is None else workers,
        random_seed=47 if seed is None else seed,
        minimize_finish_time_after_proof=shorten,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=SUITES, nargs="+")
    parser.add_argument("--snapshot", type=Path, help="saved scan from the bundled SDE")
    parser.add_argument("--output", type=Path, required=True, help="new JSONL file")
    parser.add_argument("--desktop", action="store_true", help="use the UI solver defaults")
    parser.add_argument("--time-limit", type=float, help="solver seconds per case")
    parser.add_argument("--workers", type=int)
    parser.add_argument("--seed", type=int, help="search seed, independent of map seeds")
    parser.add_argument(
        "--extend-from", type=float, help="first solve for this many seconds and reuse its route"
    )
    parser.add_argument("--shorten", action="store_true", help="spend spare time on route duration")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--case", nargs="+", help="exact case IDs from a previous run")
    selection.add_argument("--retry", type=Path, help="rerun only unfinished or failed rows")
    args = parser.parse_args()
    suites = args.suite or [s for s in SUITES if s != "snapshot" or args.snapshot]
    try:
        config = solver_config(args.desktop, args.time_limit, args.workers, args.seed, args.shorten)
        if args.extend_from is not None and not 0 < args.extend_from < math.inf:
            parser.error("--extend-from must be positive and finite")
        previous = open_cases(args.retry) if args.retry else {}
        requested = set(previous) if args.retry else set(args.case or ())
        cases = {c.key: c for c in catalog(suites, args.snapshot)}
        missing = requested - cases.keys()
        if missing:
            parser.error(f"cases unavailable in these suites, including {min(missing)}")
        if args.retry or args.case:
            cases = {key: case for key, case in cases.items() if key in requested}
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    if not cases:
        print("No open cases.")
        return 0
    args.output.parent.mkdir(exist_ok=True, parents=True)
    metadata = report.metadata(__file__)
    metadata["runner_sha256"] = runner_digest()
    if args.snapshot and "snapshot" in suites:
        metadata["snapshot_sha256"] = hashlib.sha256(args.snapshot.read_bytes()).hexdigest()
    stats: Counter[str] = Counter()
    times: list[float] = []
    failures = 0
    reference_timeouts = 0
    try:
        stream = args.output.open("x", encoding="utf-8")
    except OSError as error:
        parser.error(str(error))
    # Includes cold imports, input preparation, external validation and process startup.
    assert config.max_time_seconds is not None
    watchdog = config.max_time_seconds + (args.extend_from or 0) + 30
    with stream:
        for index, row in enumerate(
            run_cases(
                cases.values(), config, previous, watchdog=watchdog, extend_from=args.extend_from
            ),
            1,
        ):
            record = {
                **metadata,
                "seed": config.random_seed,
                "seconds": config.max_time_seconds,
                "workers": config.num_workers,
                **row,
            }
            print(json.dumps(record, sort_keys=True, allow_nan=False), file=stream, flush=True)
            stats[str(row["status"])] += 1
            if row.get("reference_status") == "timeout":
                reference_timeouts += 1
            if "error" in row:
                failures += 1
                print(f"{row['case']} {row['error']}", file=sys.stderr, flush=True)
            duration = row.get("solve_seconds")
            if isinstance(duration, float):
                times.append(duration)
            if index % 100 == 0 or index == len(cases):
                print(f"{index}/{len(cases)}  {dict(stats)}", flush=True)
    if times:
        p95 = sorted(times)[math.ceil(len(times) * 0.95) - 1]
        print(f"Solver median {median(times) * 1000:.2f} ms, p95 {p95 * 1000:.2f} ms")
    if reference_timeouts:
        print(f"Independent proofs unfinished: {reference_timeouts}. Rerun with --retry.")
    return int(failures > 0 or reference_timeouts > 0)


if __name__ == "__main__":
    raise SystemExit(main())
