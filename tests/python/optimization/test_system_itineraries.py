"""Cross-check dense return trips against the independent pickup/delivery circuit."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import datetime

import pytest
from ortools.sat.python import cp_model

from eve_courier_optimizer._native import ExactStrategy, IndexedRouteProblem
from eve_courier_optimizer.domain import CollateralMode, TravelTimeModel
from eve_courier_optimizer.optimization.native_route_solver import NativeRouteSolver
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import VerifiedRoute
from tests.oracle.pickup_delivery import PickupDeliveryModel
from tests.support.scenarios import make_contract, make_snapshot, reward_constraints


def test_repeated_visits_match_event_circuit(now: datetime, tiny_graph: UniverseGraph) -> None:
    rng = random.Random(872)
    for case in range(12):
        # Four legs, two visits to Beta. Vary which bookings must compete
        # on the same leg, and whether a load can stay aboard across Beta.
        jobs = [
            make_contract(
                now,
                i,
                origin,
                destination,
                reward=rng.randint(80, 110),
                volume=rng.randint(0, 40),
                collateral=rng.randint(0, 50),
            )
            for i, (origin, destination) in enumerate(
                [
                    (101, 102),
                    (102, 103),
                    (103, 102),
                    (102, 101),
                    (101, 103),
                    (103, 101),
                    (102, 101),
                    (101, 102),
                ],
                1,
            )
        ]
        constraints = replace(
            reward_constraints(
                now, horizon=40 + 14 * (case % 2), collateral=90, mode=CollateralMode.ROLLING
            ),
            return_to_start=True,
            cargo_capacity_units=65,
            max_simultaneous_contracts=2 + case % 2,
            travel=TravelTimeModel(10, case % 2),
        )
        problem = RouteProblem.from_snapshot(make_snapshot(now, *jobs), tiny_graph, constraints)
        engine = NativeRouteSolver(problem, tiny_graph)
        seed = engine.build_initial_route()
        assert seed is not None
        answer = engine.maximize_reward(seed, 3, workers=1 + case % 2)
        assert answer.complete
        model = PickupDeliveryModel(problem)
        cp = cp_model.CpSolver()
        cp.parameters.num_search_workers = 1
        cp.parameters.max_time_in_seconds = 5
        assert cp.solve(model.model) == cp_model.OPTIMAL
        assert answer.upper_bound_units == cp.value(model.total_reward_units)
        if answer.objective_units is not None:
            seed = VerifiedRoute.verify(
                problem, tiny_graph, answer.visits, answer.selected_contract_ids
            )
        assert seed.reward_units == answer.upper_bound_units


@pytest.mark.parametrize("workers", [1, 4])
def test_odd_closed_trip_releases_resources_before_loading(workers: int) -> None:
    # Each edge can hold exactly two contracts. Pickups at Beta and Gamma
    # depend on releasing the incoming parcels and their collateral first.
    problem = IndexedRouteProblem(
        jump_distances=[[0, 1, 1], [1, 0, 1], [1, 1, 0]],
        tasks=[(u, v, 5, 8, 7, 42, 42, 0) for u, v in [(0, 1), (1, 2), (2, 0)] for _ in range(2)],
        finish_system=0,
        horizon_seconds=42,
        seconds_per_jump=10,
        service_seconds=1,
        parcel_limit=2,
        cargo_capacity=10,
        collateral_budget=16,
        rolling_collateral=True,
    )
    exact = problem.maximize_reward(28, 1, workers)
    result = exact.search
    assert result.complete and result.reward == 42
    assert result.route == [1, 2, -1, -2, 3, 4, -3, -4, 5, 6, -5, -6]
    interrupted = problem.maximize_reward(28, 0, workers).search
    assert not interrupted.complete and interrupted.reward == 28 and interrupted.route is None


@pytest.mark.parametrize("size", [63, 64, 65])
def test_task_mask_never_truncates_a_manifest(size: int) -> None:
    problem = IndexedRouteProblem(
        jump_distances=[[0, 1], [1, 0]],
        tasks=[(i % 2, 1 - i % 2, 0, 0, 1, 2, 2, 0) for i in range(size)],
        finish_system=0,
        horizon_seconds=2,
        seconds_per_jump=1,
        service_seconds=0,
        parcel_limit=size,
        cargo_capacity=0,
        collateral_budget=0,
        rolling_collateral=True,
    )
    exact = problem.maximize_reward(size - 1, 2)
    result = exact.search
    assert result.complete and result.reward == size and result.route
    assert sorted(code for code in result.route if code > 0) == list(range(1, size + 1))


@pytest.mark.parametrize("ports", [10, 11, 16, 22])
def test_trip_search_is_independent_of_the_partition_limit(ports: int) -> None:
    # Each delivery costs one jump, plus the final return. At most three
    # destinations (three jobs each) can be served in four jumps.
    problem = IndexedRouteProblem(
        jump_distances=[[int(i != j) for j in range(ports)] for i in range(ports)],
        tasks=[(0, j, 1, 1, 1, 4, 4, 0) for j in range(1, ports)] * 3,
        finish_system=0,
        horizon_seconds=4,
        seconds_per_jump=1,
        service_seconds=0,
        parcel_limit=9,
        cargo_capacity=9,
        collateral_budget=9,
        rolling_collateral=True,
    )
    exact = problem.maximize_reward(5, 2)
    result = exact.search
    assert exact.strategy == ExactStrategy.SYSTEM_VISITS
    assert result.complete and result.reward == 9 and result.route is not None
    assert len({(abs(code) - 1) % (ports - 1) for code in result.route}) == 3
