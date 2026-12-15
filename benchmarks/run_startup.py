"""Measure the first OR-Tools load and solve in a fresh planner process."""

import sys
from time import perf_counter

from benchmarks import report
from benchmarks.run_stress import prepare_case
from eve_courier_optimizer.optimization.native_route_solver import NativeRouteSolver


def main() -> None:
    metadata = report.metadata(__file__)
    graph, problem = prepare_case("clustered_rolling")
    engine = NativeRouteSolver.from_problem(problem, graph)
    route = engine.build_initial_route()
    if "eve_courier_optimizer._bounds" in sys.modules:
        raise AssertionError("benchmark setup or route construction loaded OR-Tools early")

    started = perf_counter()
    from eve_courier_optimizer import _bounds

    loaded = perf_counter()
    result = engine.compute_trip_flow_bound(
        route, deadline=loaded + 10, limit=5, seed=17, workers=1, log=False
    )
    finished = perf_counter()
    if metadata["ortools"] != _bounds.version:
        raise AssertionError("the loaded OR-Tools version differs from the build")
    if result.status_name != "OPTIMAL" or result.upper_bound_units != 26_607:
        raise AssertionError("the trip flow model lost its expected reward ceiling")
    if {"ortools", "numpy", "pandas"}.intersection(sys.modules):
        raise AssertionError("the production planner imported an oracle dependency")
    print(
        f"OR-Tools {_bounds.version} | load {(loaded - started) * 1000:.1f} ms | "
        f"build and solve {(finished - loaded) * 1000:.1f} ms | ceiling {result.upper_bound_units}"
    )


if __name__ == "__main__":
    main()
