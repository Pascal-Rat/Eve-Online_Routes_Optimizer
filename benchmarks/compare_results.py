"""Compare repeated stress observations only when problem fingerprints and settings agree."""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import median

from eve_courier_optimizer.jsonio import json_int, json_object, json_string

type CaseKey = tuple[str, int, float, int]


def observations(paths: list[Path]) -> dict[CaseKey, list[dict[str, object]]]:
    groups: dict[CaseKey, list[dict[str, object]]] = defaultdict(list)
    for path in paths:
        for line in path.read_text().splitlines():
            row = json_object(json.loads(line), str(path))
            seconds = row["seconds"]
            if not isinstance(seconds, int | float) or isinstance(seconds, bool):
                raise ValueError(f"{path}: seconds must be numeric")
            if not math.isfinite(seconds) or seconds <= 0:
                raise ValueError(f"{path}: seconds must be finite and positive")
            if "error" in row or row.get("reference_status") == "timeout":
                raise ValueError(f"{path}: incomplete or failed observation for {row['case']}")
            case = json_string(row["case"], "case")
            if "input_seed" in row:
                case += f"-{json_int(row['input_seed'], 'input_seed')}"
            key = (
                case,
                json_int(row.get("seed", row.get("solver_seed")), "seed"),
                float(seconds),
                json_int(row["workers"], "workers"),
            )
            groups[key].append(row)
    return groups


def objective_range(rows: list[dict[str, object]], field: str) -> str:
    values = [json_int(row[field], field) for row in rows if row[field] is not None]
    if not values:
        return "unknown"
    result = str(min(values)) if min(values) == max(values) else f"{min(values)}–{max(values)}"
    return result + (" / unknown" if len(values) != len(rows) else "")


def elapsed(rows: list[dict[str, object]]) -> float:
    values: list[int | float] = []
    for row in rows:
        value = row["elapsed"]
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("elapsed must be numeric")
        values.append(value)
    return median(values)


def check_outcomes(key: CaseKey, rows: list[dict[str, object]]) -> None:
    """Any valid proof must agree with every replay, even across revisions."""
    if all(row["status"] == "proven_infeasible" for row in rows):
        if any(
            row["verified"] or row["reward"] is not None or row["bound"] is not None for row in rows
        ):
            raise ValueError(f"{key}: infeasible result contains a route or reward bound")
        return
    if any(
        row["verified"] is not True
        or row["status"] not in {"proven_optimal", "feasible_not_proven"}
        for row in rows
    ):
        raise ValueError(f"{key}: an observation has no independently verified route")
    best_reward = max(json_int(row["reward"], "reward") for row in rows)
    if any(json_int(row["bound"], "bound") < best_reward for row in rows):
        raise ValueError(f"{key}: a reward ceiling contradicts a verified route")
    if any((row["status"] == "proven_optimal") != (row["reward"] == row["bound"]) for row in rows):
        raise ValueError(f"{key}: proof status contradicts the reward interval")


def compare(
    baseline_paths: list[Path], candidate_paths: list[Path], *, fail_on_regression: bool = False
) -> str:
    baseline, candidate = observations(baseline_paths), observations(candidate_paths)
    if not baseline or baseline.keys() != candidate.keys():
        raise ValueError(
            "baseline and candidate must contain the same case/seed/budget/worker groups"
        )
    regressions: list[str] = []
    lines = [
        "Market rewards use centi-ISK. Simulations use points. Elapsed is the median in seconds.",
        "Proofs count proven-optimal runs. Each cell is baseline → candidate.",
        "",
        "| Case / seed / seconds / workers | Runs | Reward | Bound | Proofs | Elapsed |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for key in sorted(baseline):
        old, new = baseline[key], candidate[key]
        signatures = {
            (
                json_string(row["fingerprint"], "fingerprint"),
                json.dumps(row["config"], sort_keys=True),
                json.dumps(json_object(row["initial"], "initial")["config"], sort_keys=True)
                if "initial" in row
                else None,
            )
            for row in [*old, *new]
        }
        if len(signatures) != 1:
            raise ValueError(f"{key}: non-equivalent problems or solver settings")
        check_outcomes(key, [*old, *new])
        if old[0]["status"] == "proven_infeasible":
            lines.append(
                f"| {' / '.join(map(str, key))} | {len(old)} → {len(new)} | Infeasible | — | — | "
                f"{elapsed(old):.3f} → {elapsed(new):.3f} |"
            )
            continue
        proofs = [sum(row["status"] == "proven_optimal" for row in rows) for rows in (old, new)]
        floors = [min(json_int(row["reward"], "reward") for row in rows) for rows in (old, new)]
        if floors[1] < floors[0] or proofs[1] * len(old) < proofs[0] * len(new):
            regressions.append(str(key))
        lines.append(
            f"| {' / '.join(map(str, key))} | {len(old)} → {len(new)} | "
            f"{objective_range(old, 'reward')} → {objective_range(new, 'reward')} | "
            f"{objective_range(old, 'bound')} → {objective_range(new, 'bound')} | "
            f"{proofs[0]} → {proofs[1]} | {elapsed(old):.3f} → {elapsed(new):.3f} |"
        )
    if regressions:
        message = "Lower reward floor or proof rate for " + ", ".join(regressions)
        if fail_on_regression:
            raise ValueError(message)
        lines.extend(["", message])
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", nargs="+", type=Path, required=True)
    parser.add_argument("--candidate", nargs="+", type=Path, required=True)
    parser.add_argument("--fail-on-regression", action="store_true")
    args = parser.parse_args()
    try:
        summary = compare(args.baseline, args.candidate, fail_on_regression=args.fail_on_regression)
    except ValueError as error:
        parser.error(str(error))
    print(summary, end="")


if __name__ == "__main__":
    main()
