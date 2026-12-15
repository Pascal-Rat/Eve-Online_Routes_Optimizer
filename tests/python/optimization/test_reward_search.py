from datetime import datetime

import pytest

from eve_courier_optimizer.application.plan_file import solve_result_to_dict
from eve_courier_optimizer.application.planner import RoutePlan
from eve_courier_optimizer.optimization import RouteOptimizer
from eve_courier_optimizer.optimization.native_route_solver import NativeRouteSolver
from eve_courier_optimizer.optimization.reward_search import RewardSearchState
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.exhaustive_optimum import solve_exhaustively
from tests.support.scenarios import make_contract, make_snapshot, reward_constraints


def test_restricted_proof_cannot_be_promoted_to_full_pool(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    snapshot = make_snapshot(
        now,
        make_contract(now, 1, 101, 102, reward=100),
        make_contract(now, 2, 101, 102, reward=1000),
    )
    full = RouteProblem.from_snapshot(snapshot, tiny_graph, reward_constraints(now))
    restricted = full.restrict_contracts((1,))
    route = NativeRouteSolver(restricted, tiny_graph).build_initial_route()
    assert route is not None
    with pytest.raises(ValueError, match="different route problem"):
        RewardSearchState(full, route)
    search = RewardSearchState(full)
    with pytest.raises(ValueError, match="different route problem"):
        search.consider_route(route)
    restricted_solver = NativeRouteSolver(restricted, tiny_graph)
    with pytest.raises(ValueError, match="different route problem"):
        search.apply_native(restricted_solver.maximize_reward(None, 1))
    with pytest.raises(ValueError, match="different route problem"):
        search.apply_trip_flow(
            restricted_solver.compute_trip_flow_bound(
                None, deadline=0, limit=1, seed=1, workers=1, log=False
            )
        )
    with pytest.raises(ValueError, match="different route problem"):
        search.check_reference(solve_exhaustively(restricted))
    assert search.incumbent is None and not search.reference_verified
    result = RouteOptimizer(restricted, tiny_graph).solve()
    with pytest.raises(ValueError, match="different route problem"):
        RoutePlan(full, result)
    with pytest.raises(ValueError, match="different route problem"):
        solve_result_to_dict(result, full)


def test_contradictions_are_rejected_before_mutating_search(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    from eve_courier_optimizer.optimization.search_evidence import (
        CollateralBound,
        RewardSearchResult,
    )

    problem = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 102, reward=100)),
        tiny_graph,
        reward_constraints(now),
    )
    solver = NativeRouteSolver(problem, tiny_graph)
    route = solver.build_initial_route()
    assert route is not None
    state = RewardSearchState(problem, route)
    with pytest.raises(RuntimeError, match="contradicts"):
        state.apply_collateral(CollateralBound(problem, 99, ()))
    with pytest.raises(RuntimeError, match="contradicts"):
        state.apply_native(RewardSearchResult(problem, None, None, True, 1, 0))
    assert state.incumbent is route and state.upper_bound_units == 100
    assert state.reward_proven
    empty = RewardSearchState(problem)
    empty.apply_collateral(CollateralBound(problem, 99, ()))
    with pytest.raises(RuntimeError, match="contradicts"):
        empty.consider_route(route)
    assert empty.incumbent is None and empty.upper_bound_units == 99
