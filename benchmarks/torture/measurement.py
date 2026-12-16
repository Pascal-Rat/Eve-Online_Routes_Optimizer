"""Check returned routes and proofs outside the timed optimization interval."""

import sys
from dataclasses import asdict, replace
from time import perf_counter

from benchmarks import report
from benchmarks.torture.scenarios import Case
from eve_courier_optimizer.domain import ProofStatus, SolveResult, planned_visits
from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import simulate_and_verify


def verify_result(graph: UniverseGraph, problem: RouteProblem, result: SolveResult) -> None:
    problem.require_result(result)
    proof = result.certificate
    if not proof.scope_untruncated or not problem.scope.is_untruncated:
        raise ValueError("truncated search scope")
    reward, ceiling = proof.objective_units, proof.best_bound_units
    if proof.status in (ProofStatus.UNKNOWN, ProofStatus.PROVEN_INFEASIBLE):
        if (
            reward is not None
            or proof.feasibility_verified
            or result.route
            or result.travel_legs
            or result.selected_contract_ids
            or result.total_reward_units
            or result.finish_seconds
        ):
            raise ValueError("route reported without a feasible status")
        if proof.status is ProofStatus.PROVEN_INFEASIBLE and ceiling is not None:
            raise ValueError("infeasibility with a feasible reward ceiling")
        return
    if not proof.feasibility_verified or reward is None or ceiling is None or ceiling < reward:
        raise ValueError("invalid reward interval")
    if (proof.status is ProofStatus.PROVEN_OPTIMAL) != (reward == ceiling):
        raise ValueError("proof status disagrees with reward interval")

    selected = result.selected_contract_ids
    replay = simulate_and_verify(problem, graph, planned_visits(result.travel_legs), selected)
    if not replay.report.valid:
        raise ValueError(f"replay rejected route: {replay.report.violations}")
    if (
        len(set(selected)) != len(selected)
        or replay.steps != result.route
        or replay.travel_legs != result.travel_legs
        or replay.finish_seconds != result.finish_seconds
        or not replay.total_reward_units == result.total_reward_units == reward
    ):
        raise ValueError("replay disagrees with the published route")


def check_optimum(result: SolveResult, optimum: int | None) -> None:
    """An incomplete result is legitimate if its interval still admits the true optimum."""
    proof = result.certificate
    reward, ceiling = proof.objective_units, proof.best_bound_units
    if optimum is None:
        if reward is not None:
            raise ValueError("independent model found no feasible route")
    elif (
        proof.status is ProofStatus.PROVEN_INFEASIBLE
        or (reward is not None and reward > optimum)
        or (ceiling is not None and ceiling < optimum)
    ):
        raise ValueError(
            f"independent optimum {optimum} contradicts {proof.status} "
            f"with reward {reward} and ceiling {ceiling}"
        )


def _worker_peak_mib() -> float | None:
    """Process high-water mark, including the graph and any earlier cases."""
    if sys.platform not in {"linux", "darwin"}:
        return None
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024**2 if sys.platform == "darwin" else 1024)


def measure(
    case: Case,
    config: SolverConfig,
    expected: str | None = None,
    *,
    extend_from: float | None = None,
) -> dict[str, object]:
    started = perf_counter()
    graph, problem = case.prepare()
    if expected and problem.fingerprint != expected:
        raise ValueError("input fingerprint changed since the previous run")
    prepared = perf_counter()
    previous = None
    initial_fields = None
    if extend_from is not None:
        initial = replace(config, max_time_seconds=extend_from)
        previous = RouteOptimizer(problem, graph, config=initial).solve()
        verify_result(graph, problem, previous)
        initial_fields = report.result_fields(problem, initial, previous)
    solver = RouteOptimizer(problem, graph, config=config)
    ready = perf_counter()
    result = solver.solve(previous=previous)
    finished = perf_counter()
    verify_result(graph, problem, result)
    scope, limits = problem.scope, problem.constraints
    security = limits.security
    terminal = limits.terminal_system_id
    row = report.result_fields(problem, config, result)
    if previous is not None:
        if previous.certificate.feasibility_verified and (
            not result.certificate.feasibility_verified
            or (result.total_reward_units, -result.finish_seconds)
            < (previous.total_reward_units, -previous.finish_seconds)
        ):
            raise ValueError("extension lost a verified route")
        row["initial"] = initial_fields
    row.update(
        worker_peak_mib=_worker_peak_mib(),
        elapsed=prepared - started + (finished - ready),
        preparation=prepared - started,
        solve_seconds=finished - ready,
        observed=scope.snapshot_fetched_at.isoformat(),
        sde=scope.sde_build_number,
        listings=scope.public_couriers_seen,
        excluded=dict(scope.policy_exclusions),
        reduced=dict(scope.safe_reductions),
        systems=len(problem.endpoint_system_ids),
        active=len(problem.active_shipments),
        aboard=problem.initial_parcel_count,
        waypoints=len(limits.required_system_ids),
        horizon=limits.horizon_seconds,
        mode=limits.collateral_mode.value,
        finish="loop" if limits.return_to_start else "open" if terminal is None else "fixed",
        start=limits.start_system_id,
        terminal=terminal,
        cargo=limits.cargo_capacity_units,
        wallet=limits.collateral_budget_units,
        slots=limits.max_simultaneous_contracts,
        jump_seconds=limits.travel.seconds_per_jump,
        service_seconds=limits.travel.service_seconds,
        blocked=len(security.gank_avoided_system_ids | security.threat_avoided_system_ids),
        units="0.01 ISK" if case.suite in {"snapshot", "empire"} else "synthetic",
        phases=[asdict(step) for step in solver.steps],
    )
    if case.suite == "small":
        # Separate CP-SAT event model with its own deadline, outside solve time.
        from tests.oracle.pickup_delivery import optimal_reward

        try:
            optimum = optimal_reward(problem, seconds=20)
        except TimeoutError:
            row["reference_status"] = "timeout"
        else:
            check_optimum(result, optimum)
            row["reference_status"] = "checked"
            row["reference_reward"] = optimum
    return row
