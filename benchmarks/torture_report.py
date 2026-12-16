"""Turn one or more JSONL runs into a standalone, filterable offline report."""

import argparse
import json
from pathlib import Path

from eve_courier_optimizer.jsonio import json_object, json_string

# Keep the raw observations in JSONL. The dashboard needs no player data or route IDs.
FIELDS = (
    "case",
    "suite",
    "status",
    "mode",
    "finish",
    "listings",
    "eligible",
    "horizon",
    "observed",
    "seconds",
    "workers",
    "solve_seconds",
    "preparation",
    "worker_peak_mib",
    "reward",
    "bound",
    "units",
    "gap",
    "selected",
    "finish_seconds",
    "solver_status",
    "verified",
    "reference_status",
    "active",
    "waypoints",
    "blocked",
    "systems",
    "seed",
    "sde",
    "fingerprint",
)


def observations(paths: list[Path]) -> list[dict[str, object]]:
    cases: dict[str, list[dict[str, object]]] = {}
    fingerprints: dict[str, str] = {}
    for path in paths:
        with path.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, 1):
                row = json_object(json.loads(line), f"{path}:{number}")
                key = json_string(row["case"], "case")
                if "fingerprint" in row:
                    digest = json_string(row["fingerprint"], "fingerprint")
                    if fingerprints.setdefault(key, digest) != digest:
                        raise ValueError(f"{key} changed inputs. Generate a separate report.")
                display = {field: row.get(field) for field in FIELDS}
                if "reference_reward" in row:
                    display["reference_status"] = "checked"
                if "error" in row:
                    display["error"] = str(row["error"]).splitlines()[-1]
                runs = cases.setdefault(key, [])
                if not runs and "initial" in row:
                    first = json_object(row["initial"], "initial")
                    if first.get("fingerprint") != display["fingerprint"]:
                        raise ValueError(f"{key} changed inputs during extension")
                    before = {field: first[field] for field in FIELDS if field in first}
                    runs.append(
                        {
                            **display,
                            **before,
                            "solve_seconds": first["solver_wall"],
                            "worker_peak_mib": None,
                            "reference_status": None,
                        }
                    )
                runs.append(display)
    if not cases:
        raise ValueError("no measurements")
    return [
        dict(first=runs[0], last=runs[-1] if len(runs) > 1 else None) for runs in cases.values()
    ]


def render(paths: list[Path]) -> str:
    template = Path(__file__).with_name("torture") / "dashboard.html"
    # JSON inside a script element must never contain a closing HTML tag.
    data = json.dumps(observations(paths), separators=(",", ":"), allow_nan=False).replace(
        "<", "\\u003c"
    )
    return template.read_text(encoding="utf-8").replace("__ROWS__", data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "runs", type=Path, nargs="+", help="first sweep followed by retries in order"
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    page = render(args.runs)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(page)


if __name__ == "__main__":
    main()
