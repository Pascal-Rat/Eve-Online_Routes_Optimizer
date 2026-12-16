from __future__ import annotations

import random
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from ortools.sat.python import cp_model

from eve_courier_optimizer.domain import ActiveShipment, CollateralMode, TravelTimeModel
from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig
from eve_courier_optimizer.optimization.native_route_solver import NativeRouteSolver
from eve_courier_optimizer.optimization.search_evidence import NativeOutcome
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.exhaustive_optimum import solve_exhaustively
from eve_courier_optimizer.verification.route_replay import simulate_and_verify
from tests.support.scenarios import make_contract, make_snapshot
from tests.support.scenarios import reward_constraints as constraints


def test_batches_match_exhaustive_optima_across_route_shapes(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    rng = random.Random(8203)
    for _case in range(100):
        origin, destination = rng.choice(((101, 103), (103, 101)))
        items = tuple(
            make_contract(
                now,
                i + 1,
                origin,
                destination,
                volume=rng.randint(0, 60),
                collateral=rng.randint(0, 90),
                reward=rng.randint(0, 1000),
            )
            for i in range(rng.randint(1, 7))
        )
        limits = replace(
            constraints(now, horizon=rng.randint(20, 250)),
            start_system_id=rng.choice((1, 2, 3)),
            return_to_start=False,
            finish_system_id=rng.choice((None, 1, 2, 3)),
            cargo_capacity_units=rng.randint(30, 150),
            collateral_budget_units=rng.randint(90, 500),
            max_simultaneous_contracts=rng.choice((None, 1, 2)),
            travel=TravelTimeModel(10, rng.choice((0, 2, 5))),
        )
        problem = RouteProblem.from_snapshot(make_snapshot(now, *items), tiny_graph, limits)
        native = NativeRouteSolver(problem, tiny_graph)
        answer = native.solve_single_lane(None, 2)
        if not problem.contracts:
            assert answer is None
            continue
        assert answer is not None and answer.outcome is NativeOutcome.OPTIMAL
        assert answer.candidate is not None
        assert answer.upper_bound_units == solve_exhaustively(problem).objective_units
        simulation = answer.candidate.simulation
        replay = simulate_and_verify(
            problem, tiny_graph, simulation.visits, simulation.selected_contract_ids
        )
        assert replay.report.valid
        assert (
            replay.total_reward_units == simulation.total_reward_units == answer.upper_bound_units
        )


def test_batch_guards_preserve_general_solver_cases(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 103)), tiny_graph, constraints(now)
    )

    def unsupported(problem: RouteProblem) -> bool:
        engine = NativeRouteSolver(problem, tiny_graph)
        return engine.solve_single_lane(None, 1) is None

    for limits in (
        replace(problem.constraints, collateral_mode=CollateralMode.ROLLING),
        replace(problem.constraints, horizon_seconds=86_401),
        replace(problem.constraints, required_system_ids=frozenset({2})),
        replace(problem.constraints, return_to_start=False, finish_system_id=3, horizon_seconds=1),
    ):
        assert unsupported(
            RouteProblem.from_snapshot(
                make_snapshot(now, make_contract(now, 1, 101, 103)), tiny_graph, limits
            )
        )
    active = ActiveShipment(problem.contracts[0], now + timedelta(hours=1), picked=True)
    assert unsupported(replace(problem, contracts=(), active_shipments=(active,)))
    for items in (
        (make_contract(now, 1, 101, 101),),
        (make_contract(now, 1, 101, 103), make_contract(now, 2, 102, 103)),
    ):
        assert unsupported(
            RouteProblem.from_snapshot(make_snapshot(now, *items), tiny_graph, constraints(now))
        )
    engine = NativeRouteSolver(problem, tiny_graph)
    answer = engine.solve_single_lane(None, 0)
    assert answer is not None and answer.outcome is NativeOutcome.INTERRUPTED
    assert answer.upper_bound_units is None
    with pytest.raises(ValueError):
        engine.solve_single_lane(None, -1)


def test_dense_batch_proof_avoids_full_event_model(
    now: datetime, tiny_graph: UniverseGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(
            now, *(make_contract(now, i, 101, 103, volume=40, reward=i) for i in range(1, 41))
        ),
        tiny_graph,
        replace(constraints(now, horizon=100), collateral_budget_units=10000),
    )

    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("the single-lane proof should avoid the full event model")

    monkeypatch.setattr("tests.oracle.pickup_delivery.PickupDeliveryModel", unexpected)
    result = RouteOptimizer(
        problem, tiny_graph, config=SolverConfig(minimize_finish_time_after_proof=False)
    ).solve()
    assert result.certificate.status.value == "proven_optimal"
    assert result.certificate.solver_status == "SINGLE_LANE_PACKING_OPTIMAL"
    assert result.certificate.feasibility_verified and result.certificate.scope_untruncated


def test_native_corridor_proof_uses_no_cp_sat(monkeypatch: pytest.MonkeyPatch) -> None:
    from benchmarks.run_stress import prepare_case

    graph, problem = prepare_case("corridor_capacity")
    monkeypatch.setattr(cp_model.CpSolver, "solve", Mock(side_effect=AssertionError))
    result = RouteOptimizer(problem, graph, config=SolverConfig(max_time_seconds=5)).solve()
    assert result.certificate.feasibility_verified
    assert result.certificate.solver_status == "SINGLE_LANE_PACKING_OPTIMAL"
    assert result.total_reward_units == result.certificate.best_bound_units == 7371


@pytest.mark.parametrize("count", [1024, 1025])
def test_one_more_listing_keeps_the_same_packing_proof(count: int) -> None:
    from benchmarks.run_stress import prepare_synthetic

    graph, problem = prepare_synthetic("corridor_capacity", seed=17, listings=count)
    result = RouteOptimizer(
        problem,
        graph,
        config=SolverConfig(max_time_seconds=5, minimize_finish_time_after_proof=False),
    ).solve()
    assert len(problem.contracts) == count
    assert result.certificate.solver_status == "SINGLE_LANE_PACKING_OPTIMAL"
    assert result.certificate.best_bound_units == result.total_reward_units == 11_759
    assert result.finish_seconds == 688


def test_packing_handles_the_largest_native_manifest_without_recursion() -> None:
    from eve_courier_optimizer._native import IndexedRouteProblem

    count = 65_535
    problem = IndexedRouteProblem(
        jump_distances=[[0, 1], [1, 0]],
        tasks=[(0, 1, 1, 0, 1, 100_000, 100_000, 0)] * count,
        finish_system=0,
        horizon_seconds=100_000,
        seconds_per_jump=1,
        service_seconds=0,
        parcel_limit=count,
        cargo_capacity=count,
        collateral_budget=0,
        rolling_collateral=False,
    )
    answer = problem.solve_single_lane(-1, 5)
    assert answer is not None and answer.complete and answer.reward == count
    assert answer.route is not None and len(answer.route) == 2 * count
