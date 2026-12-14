from __future__ import annotations

import random
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from ortools.sat.python import cp_model

from eve_courier_optimizer.domain import ActiveShipment, CollateralMode, TravelTimeModel
from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig
from eve_courier_optimizer.optimization.models.pickup_delivery import PickupDeliveryModel
from eve_courier_optimizer.optimization.search import locked_loop
from eve_courier_optimizer.optimization.search.locked_loop import solve_loop
from eve_courier_optimizer.optimization.search.route_insertion import construct_incumbent
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.exhaustive_optimum import solve_exhaustively
from eve_courier_optimizer.verification.route_replay import simulate_and_verify
from tests.support.scenarios import make_contract, make_snapshot
from tests.support.scenarios import reward_constraints as constraints

native = pytest.mark.skipif(
    locked_loop.native_solver is None, reason="optional C++ extension unavailable"
)


@native
def test_loop_matches_independent_reference_and_verifies_witnesses(
    now: datetime,
    tiny_graph: UniverseGraph,
) -> None:
    rng = random.Random(807)
    for _ in range(128):
        items = tuple(
            make_contract(
                now,
                i + 1,
                rng.choice((101, 102, 103)),
                rng.choice((101, 102, 103)),
                volume=rng.randint(0, 70),
                collateral=rng.randint(0, 80),
                reward=rng.randint(0, 1000),
            )
            for i in range(6)
        )
        c = replace(
            constraints(now, horizon=rng.randint(30, 200)),
            cargo_capacity_units=rng.randint(20, 100),
            collateral_budget_units=rng.randint(100, 300),
            travel=TravelTimeModel(10, rng.choice((0, 1, 5))),
            return_to_start=True,
            finish_system_id=None,
            max_simultaneous_contracts=rng.choice((None, 1, 2)),
        )
        p = RouteProblem.from_snapshot(make_snapshot(now, *items), tiny_graph, c)
        if not p.contracts:
            continue
        answer = solve_loop(p, max_time_seconds=3)
        assert answer is not None and answer.complete
        assert (
            answer.objective_units
            == answer.upper_bound_units
            == solve_exhaustively(p).objective_units
        )
        simulation = simulate_and_verify(p, tiny_graph, answer.visits, answer.selected_contract_ids)
        assert simulation.report.valid and simulation.total_reward_units == answer.objective_units


def test_rolling_seeds_respect_expiry_and_event_optimum(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    rng = random.Random(971)
    for case in range(25):
        items = tuple(
            replace(
                make_contract(
                    now,
                    i + 1,
                    rng.choice((101, 102, 103)),
                    rng.choice((101, 102, 103)),
                    volume=rng.randint(0, 40),
                    collateral=rng.randint(10, 80),
                    reward=rng.randint(1, 1000),
                ),
                date_expired=now + timedelta(seconds=rng.randint(1, 80), microseconds=case % 2),
            )
            for i in range(5)
        )
        c = replace(
            constraints(now, horizon=100, collateral=100, mode=CollateralMode.ROLLING),
            cargo_capacity_units=60,
            travel=TravelTimeModel(10, case % 3),
            return_to_start=case % 2 == 0,
            max_simultaneous_contracts=2,
        )
        p = RouteProblem.from_snapshot(make_snapshot(now, *items), tiny_graph, c)
        assert solve_loop(p, max_time_seconds=1) is None
        route = PickupDeliveryModel(p)
        seed = construct_incumbent(p, tiny_graph)
        assert seed and seed.simulation.report.valid
        cp = cp_model.CpSolver()
        cp.parameters.num_search_workers = 1
        cp.parameters.max_time_in_seconds = 3
        assert cp.solve(route.model) == cp_model.OPTIMAL
        assert seed.quality[0] <= cp.value(route.total_reward_units)


@native
def test_limits_never_certify_a_partial_search(now: datetime, tiny_graph: UniverseGraph) -> None:
    p = RouteProblem.from_snapshot(
        make_snapshot(
            now, *(make_contract(now, i, 101, 101, volume=1, collateral=1) for i in range(1, 31))
        ),
        tiny_graph,
        replace(constraints(now, horizon=300), return_to_start=True),
    )
    for seconds in (0, 1):
        answer = solve_loop(p, max_time_seconds=seconds)
        assert answer and not answer.complete and answer.upper_bound_units is None
        replay = simulate_and_verify(p, tiny_graph, answer.visits, answer.selected_contract_ids)
        assert replay.report.valid and replay.total_reward_units == answer.objective_units


@native
def test_unsupported_loop_inputs_are_declined(now: datetime, tiny_graph: UniverseGraph) -> None:
    p = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 103)),
        tiny_graph,
        replace(constraints(now), return_to_start=True),
    )
    c = p.constraints
    active = ActiveShipment(p.contracts[0], deadline=now + timedelta(seconds=30), picked=True)
    for problem in (
        replace(p, active_shipments=(active,)),
        replace(p, constraints=replace(c, return_to_start=False)),
        replace(p, constraints=replace(c, required_system_ids=frozenset({2}))),
        replace(p, constraints=replace(c, horizon_seconds=10 * 86400)),
        replace(p, contracts=(replace(p.contracts[0], reward_units=2**62 + 1),)),
        replace(p, jump_matrix={**p.jump_matrix, (1, 3): 99}),
        replace(p, jump_matrix={}),
    ):
        assert solve_loop(problem, max_time_seconds=1) is None


@native
def test_two_hour_empire_full_pool_proof() -> None:
    from benchmarks.run_stress import prepare_case

    g, p = prepare_case("empire_dst_2h")
    assert len(p.contracts) == 119
    result = RouteOptimizer(
        p,
        g,
        config=SolverConfig(
            max_time_seconds=10, random_seed=17, minimize_finish_time_after_proof=False
        ),
    ).solve()
    cert = result.certificate
    assert cert.problem_sha256 == "8d0c3a0c19efeb9586824f20e9658e86c89910e3552807d6111d0a02d2ad333c"
    assert cert.feasibility_verified and cert.scope_untruncated
    assert cert.solver_status == "LOCKED_LOOP_OPTIMAL"
    assert cert.best_bound_units == result.total_reward_units == 9_615_152_700
    assert result.finish_seconds <= 7200


def test_portable_fallback_without_extension(monkeypatch: pytest.MonkeyPatch) -> None:
    from benchmarks.run_stress import prepare_case

    monkeypatch.setattr(locked_loop, "native_solver", None)
    g, p = prepare_case("empire_dst")
    result = RouteOptimizer(
        p,
        g,
        config=SolverConfig(
            max_time_seconds=10, random_seed=17, minimize_finish_time_after_proof=False
        ),
    ).solve()
    assert result.certificate.feasibility_verified and result.certificate.scope_untruncated
    assert result.total_reward_units == result.certificate.best_bound_units == 5_800_000_000
