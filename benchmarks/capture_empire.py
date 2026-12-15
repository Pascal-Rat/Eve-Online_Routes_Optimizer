"""Opt-in live acquisition for the offline torture suite."""

import argparse
from pathlib import Path

from eve_courier_optimizer.application.planner import CourierPlanner
from eve_courier_optimizer.eve.esi import EsiClient, default_cache_path
from eve_courier_optimizer.eve.http import ResponseCache
from eve_courier_optimizer.eve.snapshot_file import write_snapshot
from eve_courier_optimizer.routing.universe import load_bundled_graph


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new filename to preserve the previous observation")
    graph = load_bundled_graph()
    client = EsiClient(cache=ResponseCache(default_cache_path()))
    planner = CourierPlanner(graph, client, progress=print)
    snapshot = planner.scan(tuple(sorted(graph.empire_region_ids())))
    write_snapshot(args.output, snapshot)
    print(
        f"{snapshot.fetched_at.isoformat()}  {len(snapshot.contracts)} couriers across "
        f"{len(snapshot.region_ids)} regions, SDE {snapshot.sde_build_number}"
    )
    if snapshot.system_kills_fetched_at is None:
        print("System activity unavailable. The activity comparison will be omitted.")


if __name__ == "__main__":
    main()
