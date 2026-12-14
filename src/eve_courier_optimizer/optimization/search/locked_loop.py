"""Exact reward search for closed trips with collateral locked at departure."""

from time import perf_counter

from eve_courier_optimizer.domain import ActionKind, CollateralMode, PlannedAction
from eve_courier_optimizer.optimization.search import SearchResult
from eve_courier_optimizer.routing.route_problem import RouteProblem

native_solver = None
try:
    from eve_courier_optimizer.optimization.search import _loop
except ImportError:
    pass
else:
    native_solver = _loop.solve


def solve_loop(problem: RouteProblem, *, max_time_seconds: float) -> SearchResult | None:
    """Decline unsupported problems intact. Only exhaustive completion gives a ceiling."""
    started = perf_counter()
    c = problem.constraints
    if (
        native_solver is None
        or problem.active_shipments
        or c.required_system_ids
        or c.collateral_mode != CollateralMode.LOCKED
        or c.terminal_system_id != c.start_system_id
        or len(problem.contracts) > 256
        or not problem.contracts
        or any(job.days_to_complete * 86400 < c.horizon_seconds for job in problem.contracts)
    ):
        return None

    jobs = sorted(problem.contracts, key=lambda job: -job.reward_units)
    systems = {c.start_system_id: 0}
    for job in jobs:
        systems.setdefault(job.origin_system_id, len(systems))
        systems.setdefault(job.destination_system_id, len(systems))
    if len(systems) > 256:
        return None
    matrix = [[problem.jump_matrix.get((a, b), -1) for b in systems] for a in systems]
    inputs = [
        (
            systems[j.origin_system_id],
            systems[j.destination_system_id],
            j.volume_units,
            j.collateral_units,
            j.reward_units,
        )
        for j in jobs
    ]
    try:
        complete, reward, path, states = native_solver(
            matrix,
            inputs,
            c.horizon_seconds,
            c.travel.seconds_per_jump,
            2 * c.travel.service_seconds,
            c.cargo_capacity_units,
            c.collateral_budget_units,
            c.max_simultaneous_contracts or len(jobs),
            min(max_time_seconds, 3600.0),
        )
    except (ValueError, TypeError, OverflowError):
        # The extension validates the metric and its fixed-width numeric ranges.
        return None
    visits = tuple(
        PlannedAction(
            ActionKind.PICKUP if code > 0 else ActionKind.DELIVERY, jobs[abs(code) - 1].contract_id
        )
        for code in path
    )
    ids = tuple(sorted(jobs[code - 1].contract_id for code in path if code > 0))
    return SearchResult(
        reward,
        reward if complete else None,
        visits,
        ids,
        complete,
        states,
        perf_counter() - started,
    )
