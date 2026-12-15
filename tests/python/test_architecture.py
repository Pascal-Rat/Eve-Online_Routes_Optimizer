from __future__ import annotations

import ast
from importlib.util import resolve_name
from pathlib import Path

import eve_courier_optimizer

PACKAGE = "eve_courier_optimizer"
SOURCE = Path(eve_courier_optimizer.__file__).parent
ALLOWED_DEPENDENCIES: dict[str, set[str]] = {
    "domain": {"domain"},
    "jsonio": set(),
    "routing": {"_native", "domain", "jsonio", "routing"},
    "verification": {"domain", "routing", "verification"},
    "eve": {"domain", "jsonio", "routing", "eve"},
    "optimization": {
        "",
        "_native",
        "_bounds",
        "domain",
        "jsonio",
        "routing",
        "verification",
        "optimization",
    },
    "application": {
        "domain",
        "jsonio",
        "routing",
        "verification",
        "eve",
        "optimization",
        "application",
    },
    "cli": {"domain", "routing", "eve", "optimization", "application", "web", "cli"},
    "web": {"", "domain", "jsonio", "routing", "eve", "optimization", "application", "web"},
}


def imports(path: Path) -> list[str]:
    relative = path.relative_to(SOURCE).with_suffix("")
    package = PACKAGE + "." + ".".join(relative.parts[:-1])
    package = package.rstrip(".")
    dependencies: list[str] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            dependencies.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            target = (
                resolve_name("." * node.level + (node.module or ""), package)
                if node.level
                else node.module or ""
            )
            children: list[str] = []
            for alias in node.names:
                child = target + "." + alias.name
                if child.startswith(PACKAGE + "."):
                    local = SOURCE.joinpath(*child.removeprefix(PACKAGE + ".").split("."))
                    if local.with_suffix(".py").exists() or local.is_dir():
                        children.append(child)
            dependencies.extend(children or [target])
    return dependencies


def test_dependencies_follow_domain_and_interface_boundaries() -> None:
    violations: list[str] = []
    for path in SOURCE.rglob("*.py"):
        relative = path.relative_to(SOURCE).with_suffix("")
        owner = relative.parts[0]
        if owner in {"__init__", "__main__"}:
            continue
        assert owner in ALLOWED_DEPENDENCIES, f"declare the dependency boundary for {relative}"
        for dependency in imports(path):
            if dependency != PACKAGE and not dependency.startswith(PACKAGE + "."):
                if dependency.startswith(("ortools", "tests.oracle")):
                    violations.append(f"{relative} depends on the solver: {dependency}")
                continue
            local = dependency.removeprefix(PACKAGE).lstrip(".")
            area = local.split(".")[0]
            if owner in {"cli", "web"} and local == "routing.route_problem":
                violations.append(f"{relative} bypasses CourierPlanner")
            if area not in ALLOWED_DEPENDENCIES[owner]:
                violations.append(f"{relative} imports {dependency}")
            if (
                owner in {"application", "web", "cli"}
                and area == "optimization"
                and local != "optimization"
            ):
                violations.append(f"{relative} bypasses the public optimizer")
            if relative.parts[:2] == ("optimization", "native_route_solver") and local in {
                "optimization",
                "optimization.route_optimizer",
                "optimization.proof_certificate",
            }:
                violations.append(f"{relative} depends on its caller: {dependency}")
            if str(relative) == "application/courier_trip" and area not in {"domain", "routing"}:
                violations.append(f"courier-trip rules depend on IO or orchestration: {dependency}")
    assert not violations, "\n".join(violations)


def test_loading_the_interfaces_does_not_initialize_the_solver() -> None:
    # A fresh interpreter avoids inheriting OR-Tools from the optimization tests.
    import subprocess
    import sys

    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, eve_courier_optimizer.cli, eve_courier_optimizer.web.server\n"
            "assert 'ortools' not in sys.modules",
        ],
        check=True,
    )


def test_native_routes_do_not_load_ortools() -> None:
    import subprocess
    import sys

    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from benchmarks.run_stress import prepare_case
from eve_courier_optimizer.optimization import RouteOptimizer
from eve_courier_optimizer.web.requests import read_solver_config

for case in ("empire_dst", "empire_br_rolling", "corridor_capacity", "clustered_locked"):
    graph, problem = prepare_case(case)
    plan = RouteOptimizer(problem, graph, config=read_solver_config({})).solve()
    assert plan.certificate.feasibility_verified
    assert plan.certificate.best_bound_units == plan.total_reward_units
    assert "eve_courier_optimizer._bounds" not in sys.modules, case
    assert "ortools" not in sys.modules, case

graph, problem = prepare_case("clustered_rolling")
plan = RouteOptimizer(problem, graph, config=read_solver_config({"time_limit": 2})).solve()
assert plan.certificate.feasibility_verified
assert "eve_courier_optimizer._bounds" in sys.modules
assert all(m not in sys.modules for m in ("ortools","numpy","pandas"))
""",
        ],
        check=True,
    )
