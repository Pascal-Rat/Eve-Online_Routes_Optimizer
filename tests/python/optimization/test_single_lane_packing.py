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
        c = replace(
            constraints(now, horizon=rng.randint(20, 250)),
            start_system_id=rng.choice((1, 2, 3)),
            return_to_start=False,
            finish_system_id=rng.choice((None, 1, 2, 3)),
            cargo_capacity_units=rng.randint(30, 150),
            collateral_budget_units=rng.randint(90, 500),
            max_simultaneous_contracts=rng.choice((None, 1, 2)),
            travel=TravelTimeModel(10, rng.choice((0, 2, 5))),
        )
        p = RouteProblem.from_snapshot(make_snapshot(now, *items), tiny_graph, c)
        native = NativeRouteSolver.from_problem(p, tiny_graph)
        assert native is not None
        answer = native.solve_single_lane(None, 2)
        if not p.contracts:
            assert answer is None
            continue
        assert answer is not None and answer.complete
        assert (
            answer.upper_bound_units
            == answer.objective_units
            == solve_exhaustively(p).objective_units
        )
        sim = simulate_and_verify(p, tiny_graph, answer.visits, answer.selected_contract_ids)
        assert sim.report.valid and sim.total_reward_units == answer.objective_units


def test_batch_guards_preserve_general_solver_cases(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    p = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 103)), tiny_graph, constraints(now)
    )

    def unsupported(problem: RouteProblem) -> bool:
        engine = NativeRouteSolver.from_problem(problem, tiny_graph)
        return engine.solve_single_lane(None, 1) is None

    for c in (
        replace(p.constraints, collateral_mode=CollateralMode.ROLLING),
        replace(p.constraints, horizon_seconds=86_401),
        replace(p.constraints, required_system_ids=frozenset({2})),
        replace(p.constraints, return_to_start=False, finish_system_id=3, horizon_seconds=1),
    ):
        assert unsupported(
            RouteProblem.from_snapshot(
                make_snapshot(now, make_contract(now, 1, 101, 103)), tiny_graph, c
            )
        )
    active = ActiveShipment(p.contracts[0], now + timedelta(hours=1), picked=True)
    assert unsupported(replace(p, contracts=(), active_shipments=(active,)))
    for items in (
        (make_contract(now, 1, 101, 101),),
        (make_contract(now, 1, 101, 103), make_contract(now, 2, 102, 103)),
    ):
        assert unsupported(
            RouteProblem.from_snapshot(make_snapshot(now, *items), tiny_graph, constraints(now))
        )
    engine = NativeRouteSolver.from_problem(p, tiny_graph)
    assert engine is not None
    answer = engine.solve_single_lane(None, 0)
    assert answer is not None and not answer.complete and answer.upper_bound_units is None
    with pytest.raises(ValueError):
        engine.solve_single_lane(None, -1)


def test_dense_batch_proof_avoids_full_event_model(
    now: datetime, tiny_graph: UniverseGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = RouteProblem.from_snapshot(
        make_snapshot(
            now, *(make_contract(now, i, 101, 103, volume=40, reward=i) for i in range(1, 41))
        ),
        tiny_graph,
        replace(constraints(now, horizon=100), collateral_budget_units=10000),
    )

    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("the compact proof should avoid the full event model")

    monkeypatch.setattr("tests.oracle.pickup_delivery.PickupDeliveryModel", unexpected)
    result = RouteOptimizer(
        p, tiny_graph, config=SolverConfig(minimize_finish_time_after_proof=False)
    ).solve()
    assert result.certificate.status.value == "proven_optimal"
    assert result.certificate.solver_status == "NATIVE_BATCH_OPTIMAL"
    assert result.certificate.feasibility_verified and result.certificate.scope_untruncated


def test_native_corridor_proof_uses_no_cp_sat(monkeypatch: pytest.MonkeyPatch) -> None:
    from benchmarks.run_stress import prepare_case

    graph, problem = prepare_case("corridor_capacity")
    monkeypatch.setattr(cp_model.CpSolver, "solve", Mock(side_effect=AssertionError))
    result = RouteOptimizer(problem, graph, config=SolverConfig(max_time_seconds=5)).solve()
    assert result.certificate.feasibility_verified
    assert result.certificate.solver_status == "NATIVE_BATCH_OPTIMAL"
    assert result.total_reward_units == result.certificate.best_bound_units == 7371
