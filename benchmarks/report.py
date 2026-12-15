"""Common provenance, solver observations and append-only output for benchmark runners."""

import hashlib
import json
import platform
from dataclasses import asdict
from pathlib import Path

import eve_courier_optimizer
from eve_courier_optimizer import _native
from eve_courier_optimizer.domain import SolveResult
from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph


def metadata(runner: str) -> dict[str, object]:
    root = Path(eve_courier_optimizer.__file__).parent
    native = root.parents[1] / "native"
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        # Installed wheels contain compiled modules in place of the C++ sources.
        module = path.name.startswith(("_native.", "_bounds.")) and path.suffix in {".pyd", ".so"}
        if path.suffix == ".py" or (module and not native.is_dir()):
            digest.update(path.relative_to(root).as_posix().encode() + b"\0" + path.read_bytes())
    for path in sorted(native.rglob("*")):
        if path.suffix in {".hpp", ".cpp"}:
            digest.update(path.relative_to(native).as_posix().encode() + b"\0" + path.read_bytes())
    return dict(
        python=platform.python_version(),
        ortools=_native.ortools_version,
        native_engine=True,
        source_sha256=digest.hexdigest(),
        runner_sha256=hashlib.sha256(Path(runner).read_bytes()).hexdigest(),
    )


def measure_solve(
    graph: UniverseGraph, problem: RouteProblem, config: SolverConfig
) -> dict[str, object]:
    result = RouteOptimizer(problem, graph, config=config).solve()
    return result_fields(problem, config, result)


def result_fields(
    problem: RouteProblem, config: SolverConfig, result: SolveResult
) -> dict[str, object]:
    c = result.certificate
    return dict(
        config=asdict(config),
        workers=config.num_workers,
        seconds=config.max_time_seconds,
        eligible=len(problem.contracts),
        fingerprint=c.problem_sha256,
        scope_untruncated=c.scope_untruncated,
        verified=c.feasibility_verified,
        reward=c.objective_units,
        bound=c.best_bound_units,
        gap=c.relative_gap,
        selected=len(result.selected_contract_ids),
        selected_ids=result.selected_contract_ids,
        finish_seconds=result.finish_seconds,
        status=c.status.value,
        solver=c.solver_name,
        solver_status=c.solver_status,
        solver_wall=c.wall_time_seconds,
        trip_flow_status=c.trip_flow_status,
        trip_flow_wall=c.trip_flow_seconds,
        native_search_wall=c.native_search_seconds,
        branches=c.branches,
        conflicts=c.conflicts,
    )


def emit(row: dict[str, object], output: Path | None) -> None:
    encoded = json.dumps(row, sort_keys=True)
    print(encoded, flush=True)
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("a", encoding="utf-8") as stream:
            stream.write(encoded + "\n")
