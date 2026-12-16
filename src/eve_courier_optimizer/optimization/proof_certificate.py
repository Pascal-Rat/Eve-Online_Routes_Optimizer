"""Describe a completed search and the scope of its proof."""

from __future__ import annotations

from eve_courier_optimizer import __version__
from eve_courier_optimizer.domain import OptimalityCertificate, SolveResult, SolverStatus
from eve_courier_optimizer.optimization.reward_search import RewardSearchState
from eve_courier_optimizer.optimization.search_evidence import SearchMethod
from eve_courier_optimizer.routing.route_problem import RouteProblem


def optimality_claim(problem: RouteProblem) -> str:
    base = (
        "Objective is total courier reward under the recorded contract snapshot, SDE stargate "
        "graph, declared routing/route-shape policy, integer cargo/collateral/parcel resource "
        "model, and deterministic travel-time model."
    )
    if problem.scope.is_untruncated:
        return (
            "PROVEN OPTIMAL means no feasible route with greater reward exists among all contracts "
            "remaining after the declared endpoint/routing policy exclusions and mathematically "
            f"proof-preserving reductions. {base}"
        )
    return (
        "The solver may prove optimality only inside a heuristically truncated candidate set; it "
        "must NOT be interpreted as a global optimum over every otherwise eligible contract. "
        f"{base}"
    )


def _solver_status(search: RewardSearchState) -> SolverStatus:
    """Translate the mathematical outcome and the last contributing method for reporting."""
    method = search.method
    if search.proven_infeasible:
        return {
            SearchMethod.EXACT: SolverStatus.NATIVE_INFEASIBLE,
            SearchMethod.SINGLE_LANE_PACKING: SolverStatus.SINGLE_LANE_PACKING_INFEASIBLE,
            SearchMethod.TRIP_FLOW: SolverStatus.TRIP_FLOW_INFEASIBLE,
        }[method]
    if search.reward_proven:
        return {
            SearchMethod.TOTAL_REWARD: SolverStatus.TRIVIAL_BOUND_MATCHED,
            SearchMethod.RESOURCE: SolverStatus.RESOURCE_BOUND_MATCHED,
            SearchMethod.COLLATERAL: SolverStatus.NATIVE_COLLATERAL_OPTIMAL,
            SearchMethod.SINGLE_LANE_PACKING: SolverStatus.SINGLE_LANE_PACKING_OPTIMAL,
            SearchMethod.EXACT: SolverStatus.NATIVE_OPTIMAL,
            SearchMethod.TRIP_FLOW: SolverStatus.TRIP_FLOW_BOUND_MATCHED,
        }[method]
    if method is SearchMethod.TRIP_FLOW:
        return SolverStatus.TRIP_FLOW_BOUND
    if method in (SearchMethod.EXACT, SearchMethod.SINGLE_LANE_PACKING, SearchMethod.RESOURCE):
        return SolverStatus.NATIVE_LIMIT
    return SolverStatus.TIME_LIMIT


def build_solve_result(
    search: RewardSearchState, *, wall_time_seconds: float = 0.0, native_search_seconds: float = 0.0
) -> SolveResult:
    problem = search.problem
    simulation = search.incumbent.simulation if search.incumbent else None
    objective = simulation.total_reward_units if simulation else None
    bound = search.upper_bound_units
    if objective is not None and (search.proven_infeasible or bound is None or bound < objective):
        raise RuntimeError("proof contradicts the independently verified route")
    gap = bound - objective if bound is not None and objective is not None else None
    trip_flow = search.trip_flow_bound
    solver_name = "Native courier search"
    solver_version = __version__
    if search.method is SearchMethod.TOTAL_REWARD and search.reward_proven:
        solver_name = "Total reward bound"
    elif search.method is SearchMethod.RESOURCE:
        solver_name = "Fractional resource bound"
    elif search.method is SearchMethod.TRIP_FLOW:
        from eve_courier_optimizer._bounds import version

        solver_name = "OR-Tools CP-SAT"
        solver_version = version
    trip_flow_seconds = trip_flow.wall_time_seconds if trip_flow else 0.0
    certificate = OptimalityCertificate(
        status=search.status,
        solver_status=_solver_status(search),
        objective_units=objective,
        best_bound_units=bound,
        absolute_gap_units=gap,
        relative_gap=gap / max(1, abs(objective))
        if gap is not None and objective is not None
        else None,
        problem_sha256=problem.fingerprint,
        solver_name=solver_name,
        solver_version=solver_version,
        wall_time_seconds=wall_time_seconds,
        branches=trip_flow.branches if trip_flow else 0,
        conflicts=trip_flow.conflicts if trip_flow else 0,
        scope_untruncated=problem.scope.is_untruncated,
        feasibility_verified=simulation is not None,
        independent_reference_verified=search.reference_verified,
        claim=optimality_claim(problem),
        trip_flow_status=trip_flow.status.value if trip_flow else None,
        trip_flow_bound_units=trip_flow.upper_bound_units if trip_flow else None,
        trip_flow_seconds=trip_flow_seconds,
        trip_flow_systems=trip_flow.routed_systems if trip_flow else 0,
        incompatibility_pairs=trip_flow.pairs if trip_flow else 0,
        incompatibility_cliques=trip_flow.cliques if trip_flow else 0,
        native_search_seconds=native_search_seconds,
    )
    return SolveResult(
        selected_contract_ids=search.incumbent.selected_contract_ids if search.incumbent else (),
        route=simulation.steps if simulation else (),
        total_reward_units=simulation.total_reward_units if simulation else 0,
        finish_seconds=simulation.finish_seconds if simulation else 0,
        certificate=certificate,
        travel_legs=simulation.travel_legs if simulation else (),
    )
