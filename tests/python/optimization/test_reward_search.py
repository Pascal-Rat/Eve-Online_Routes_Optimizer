from datetime import datetime

import pytest

from eve_courier_optimizer.application.plan_file import solve_result_to_dict
from eve_courier_optimizer.application.planner import RoutePlan
from eve_courier_optimizer.domain import ProofStatus
from eve_courier_optimizer.optimization import RouteOptimizer
from eve_courier_optimizer.optimization.native_route_solver import NativeRouteSolver
from eve_courier_optimizer.optimization.reward_search import RewardSearchState
from eve_courier_optimizer.optimization.search_evidence import (
    CollateralBound,
    NativeOutcome,
    RewardSearchResult,
)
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
        state.apply_native(RewardSearchResult(problem, NativeOutcome.INFEASIBLE))
    assert state.incumbent is route and state.upper_bound_units == 100
    assert state.reward_proven
    empty = RewardSearchState(problem)
    empty.apply_collateral(CollateralBound(problem, 99, ()))
    with pytest.raises(RuntimeError, match="contradicts"):
        empty.consider_route(route)
    assert empty.incumbent is None and empty.upper_bound_units == 99


def test_missing_ceiling_alone_never_proves_infeasibility(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 102, reward=100)),
        tiny_graph,
        reward_constraints(now),
    )
    search = RewardSearchState(problem)
    search.apply_native(RewardSearchResult(problem, NativeOutcome.INTERRUPTED))
    interrupted_status = search.status
    assert interrupted_status is ProofStatus.UNKNOWN
    assert search.upper_bound_units == 100
    search.apply_native(RewardSearchResult(problem, NativeOutcome.INFEASIBLE))
    assert search.status is ProofStatus.PROVEN_INFEASIBLE
    assert search.upper_bound_units is None


def test_native_proof_can_certify_an_existing_route_without_returning_it(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(
            now,
            make_contract(now, 1, 101, 102, collateral=60),
            make_contract(now, 2, 101, 102, collateral=60),
        ),
        tiny_graph,
        reward_constraints(now, collateral=100),
    )
    route = NativeRouteSolver(problem, tiny_graph).build_initial_route()
    assert route is not None
    state = RewardSearchState(problem, route)
    initial_status = state.status
    assert initial_status is ProofStatus.FEASIBLE_NOT_PROVEN
    state.apply_native(
        RewardSearchResult(problem, NativeOutcome.OPTIMAL, upper_bound_units=route.reward_units)
    )
    assert state.status is ProofStatus.PROVEN_OPTIMAL
    assert state.incumbent is route


@pytest.mark.parametrize(
    ("outcome", "ceiling"),
    [
        (NativeOutcome.INTERRUPTED, 100),
        (NativeOutcome.INFEASIBLE, 0),
        (NativeOutcome.OPTIMAL, None),
    ],
    ids=["timeout-with-proof", "infeasible-with-reward", "optimum-without-reward"],
)
def test_native_outcome_must_agree_with_ceiling(
    now: datetime, tiny_graph: UniverseGraph, outcome: NativeOutcome, ceiling: int | None
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 102, reward=100)),
        tiny_graph,
        reward_constraints(now),
    )
    with pytest.raises(ValueError, match="certifies a reward ceiling"):
        RewardSearchResult(problem, outcome, upper_bound_units=ceiling)


def test_optimal_reward_needs_a_matching_replayed_route(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 102, reward=100)),
        tiny_graph,
        reward_constraints(now),
    )
    search = RewardSearchState(problem)
    unsupported = RewardSearchResult(problem, NativeOutcome.OPTIMAL, upper_bound_units=100)
    with pytest.raises(RuntimeError, match="matching verified route"):
        search.apply_native(unsupported)
    assert search.status is ProofStatus.UNKNOWN
