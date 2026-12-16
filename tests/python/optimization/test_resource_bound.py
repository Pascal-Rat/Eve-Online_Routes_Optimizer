"""Fractional limits must enclose every realizable route, including shared travel."""

import random
from dataclasses import replace
from datetime import datetime

import pytest

from eve_courier_optimizer.domain import CollateralMode
from eve_courier_optimizer.optimization.resource_bound import resource_ceiling
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from tests.oracle.pickup_delivery import optimal_reward
from tests.support.scenarios import make_contract, make_snapshot, reward_constraints


@pytest.mark.parametrize("mode", list(CollateralMode))
def test_resource_ceiling_covers_every_small_optimum(
    now: datetime, tiny_graph: UniverseGraph, mode: CollateralMode
) -> None:
    rng = random.Random(231)
    for _ in range(24):
        jobs = [
            make_contract(
                now,
                i,
                *rng.sample([101, 102, 103], 2),
                volume=rng.randint(0, 100),
                collateral=rng.randint(0, 100),
                reward=rng.randint(0, 1000),
            )
            for i in range(1, 5)
        ]
        problem = RouteProblem.from_snapshot(
            make_snapshot(now, *jobs),
            tiny_graph,
            reward_constraints(now, horizon=rng.randint(30, 75), collateral=100, mode=mode),
        )
        optimum = optimal_reward(problem, seconds=10)
        assert optimum is not None
        assert (
            optimum <= resource_ceiling(problem) <= sum(j.reward_units for j in problem.contracts)
        )


def test_locked_wallet_bound_keeps_integer_precision(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    reward = 2**53 + 5
    problem = RouteProblem.from_snapshot(
        make_snapshot(
            now,
            make_contract(now, 1, 101, 102, reward=reward, collateral=0),
            make_contract(now, 2, 101, 102, reward=reward, collateral=3),
            make_contract(now, 3, 101, 102, reward=reward, collateral=3),
        ),
        tiny_graph,
        reward_constraints(now, collateral=4),
    )
    assert resource_ceiling(problem) == 2 * reward + reward // 3


def test_reusable_wallet_and_cargo_are_charged_for_time_in_transit(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    jobs = [make_contract(now, i, 101, 103, reward=22, collateral=100) for i in range(1, 5)]
    limits = reward_constraints(now, horizon=44, collateral=100, mode=CollateralMode.ROLLING)
    snapshot = make_snapshot(now, *jobs)
    assert resource_ceiling(RouteProblem.from_snapshot(snapshot, tiny_graph, limits)) == 44
    limits = replace(limits, cargo_capacity_units=10, collateral_budget_units=1000)
    assert resource_ceiling(RouteProblem.from_snapshot(snapshot, tiny_graph, limits)) == 44


def test_pricing_both_resources_proves_more_than_either_alone(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    from eve_courier_optimizer.domain import TravelTimeModel
    from eve_courier_optimizer.optimization.native_route_solver import NativeRouteSolver
    from eve_courier_optimizer.optimization.proof_certificate import build_solve_result
    from eve_courier_optimizer.optimization.reward_search import RewardSearchState

    # One flight. Each resource alone permits three jobs. Together only two fit.
    jobs = [
        make_contract(now, i, 101, 102, volume=v, collateral=100 - v, reward=100)
        for i, v in enumerate([0, 0, 100, 100], 1)
    ]
    limits = replace(
        reward_constraints(now, horizon=10, collateral=100),
        return_to_start=False,
        travel=TravelTimeModel(10, 0),
    )
    problem = RouteProblem.from_snapshot(make_snapshot(now, *jobs), tiny_graph, limits)
    route = NativeRouteSolver(problem, tiny_graph).build_initial_route()
    search = RewardSearchState(problem, route)
    assert search.upper_bound_units == 400
    search.bound_remaining_reward()
    assert search.upper_bound_units == optimal_reward(problem, seconds=5) == 200
    assert build_solve_result(search).certificate.solver_status == "RESOURCE_BOUND_MATCHED"


def test_zero_budgets_admit_zero_cost_parcels(now: datetime, tiny_graph: UniverseGraph) -> None:
    job = make_contract(now, 1, 101, 102, volume=0, collateral=0, reward=17)
    limits = replace(reward_constraints(now, collateral=0), cargo_capacity_units=0)
    problem = RouteProblem.from_snapshot(make_snapshot(now, job), tiny_graph, limits)
    assert resource_ceiling(problem) == 17
