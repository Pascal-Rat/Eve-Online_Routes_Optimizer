from __future__ import annotations

import random
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from ortools.sat.python import cp_model

from eve_courier_optimizer.domain import (
    ActionKind,
    ActiveShipment,
    CollateralMode,
    PlannedAction,
    RoutableContract,
    TravelTimeModel,
)
from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig
from eve_courier_optimizer.optimization.native_route_solver import NativeRouteSolver
from eve_courier_optimizer.optimization.search_evidence import NativeOutcome, RewardSearchResult
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.exhaustive_optimum import solve_exhaustively
from eve_courier_optimizer.verification.route_replay import VerifiedRoute, simulate_and_verify
from tests.oracle.pickup_delivery import PickupDeliveryModel, optimal_reward
from tests.support.scenarios import make_contract, make_snapshot
from tests.support.scenarios import reward_constraints as constraints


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
        limits = replace(
            constraints(now, horizon=rng.randint(30, 200)),
            cargo_capacity_units=rng.randint(20, 100),
            collateral_budget_units=rng.randint(100, 300),
            travel=TravelTimeModel(10, rng.choice((0, 1, 5))),
            return_to_start=True,
            finish_system_id=None,
            max_simultaneous_contracts=rng.choice((None, 1, 2)),
        )
        problem = RouteProblem.from_snapshot(make_snapshot(now, *items), tiny_graph, limits)
        if not problem.contracts:
            continue
        engine = NativeRouteSolver(problem, tiny_graph)
        answer = engine.maximize_reward(None, 3)
        assert answer.outcome is NativeOutcome.OPTIMAL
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
        limits = replace(
            constraints(now, horizon=100, collateral=100, mode=CollateralMode.ROLLING),
            cargo_capacity_units=60,
            travel=TravelTimeModel(10, case % 3),
            return_to_start=case % 2 == 0,
            max_simultaneous_contracts=2,
        )
        problem = RouteProblem.from_snapshot(make_snapshot(now, *items), tiny_graph, limits)
        engine = NativeRouteSolver(problem, tiny_graph)
        seed = engine.build_initial_route()
        assert seed is not None and seed.simulation.report.valid
        optimum = optimal_reward(problem, seconds=3)
        assert optimum is not None and seed.reward_units <= optimum

        answer = engine.maximize_reward(seed, 1)
        assert answer.outcome is NativeOutcome.OPTIMAL
        assert answer.upper_bound_units == optimum


def test_timeout_keeps_long_manifest_unproven_until_search_completes(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(
            now, *(make_contract(now, i, 101, 101, volume=1, collateral=1) for i in range(1, 31))
        ),
        tiny_graph,
        replace(constraints(now, horizon=300), return_to_start=True),
    )
    engine = NativeRouteSolver(problem, tiny_graph)
    interrupted = engine.maximize_reward(None, 0)
    assert interrupted.outcome is NativeOutcome.INTERRUPTED
    assert interrupted.upper_bound_units is None
    assert interrupted.candidate is None

    answer = engine.maximize_reward(None, 2)
    assert answer.outcome is NativeOutcome.OPTIMAL
    assert answer.upper_bound_units == sum(job.reward_units for job in problem.contracts)
    assert answer.candidate is not None
    simulation = answer.candidate.simulation
    replay = simulate_and_verify(
        problem, tiny_graph, simulation.visits, simulation.selected_contract_ids
    )
    assert replay.report.valid
    assert replay.total_reward_units == simulation.total_reward_units == answer.upper_bound_units


@pytest.mark.parametrize("count", [28, 29, 64, 65, 130])
def test_stop_order_grows_past_cache_key_and_word_boundaries(count: int) -> None:
    from eve_courier_optimizer._native import IndexedRouteProblem

    problem = IndexedRouteProblem(
        jump_distances=[[0, 1], [1, 0]],
        tasks=[(0, 1, 1, 1, 1, 500, 500, 1)] * count,
        finish_system=0,
        horizon_seconds=500,
        seconds_per_jump=1,
        service_seconds=0,
        parcel_limit=1,
        cargo_capacity=1,
        collateral_budget=count,
        rolling_collateral=True,
    )
    exact = problem.maximize_reward(-1, 2)
    result = exact.search
    assert result.complete and result.reward == count and result.route is not None
    assert result.route == [code for i in range(1, count + 1) for code in (i, -i)]
    refined = problem.minimize_manifest_jumps([], 2 * count, 1)
    assert refined.complete and refined.route is None


def test_invalid_indexed_route_problem_is_rejected(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 103)),
        tiny_graph,
        replace(constraints(now), return_to_start=True),
    )
    for invalid_problem in (
        replace(problem, constraints=replace(problem.constraints, horizon_seconds=2**65)),
        replace(problem, contracts=(replace(problem.contracts[0], reward_units=2**62 + 1),)),
        replace(problem, jump_matrix={**problem.jump_matrix, (1, 3): -1}),
        replace(problem, jump_matrix={}),
    ):
        with pytest.raises(ValueError):
            NativeRouteSolver(invalid_problem, tiny_graph)


def test_two_hour_empire_full_pool_proof() -> None:
    from benchmarks.run_stress import prepare_case

    graph, problem = prepare_case("empire_dst_2h")
    assert len(problem.contracts) == 119
    # Instrumented builds need more time for the same exhaustive proof.
    # This test checks the certificate. Timings are tracked by the benchmarks.
    result = RouteOptimizer(
        problem,
        graph,
        config=SolverConfig(
            max_time_seconds=60, random_seed=17, minimize_finish_time_after_proof=False
        ),
    ).solve()
    cert = result.certificate
    assert cert.problem_sha256 == "8d0c3a0c19efeb9586824f20e9658e86c89910e3552807d6111d0a02d2ad333c"
    assert cert.feasibility_verified and cert.scope_untruncated
    assert cert.solver_status == "NATIVE_OPTIMAL"
    assert cert.best_bound_units == result.total_reward_units == 9_615_152_700
    assert result.finish_seconds <= 7200


def test_native_plan_without_python_cp_sat(monkeypatch: pytest.MonkeyPatch) -> None:
    from benchmarks.run_stress import prepare_case

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("Python CP-SAT invoked")

    monkeypatch.setattr(cp_model.CpSolver, "solve", unexpected)
    graph, problem = prepare_case("empire_dst")
    result = RouteOptimizer(
        problem,
        graph,
        config=SolverConfig(
            max_time_seconds=10, random_seed=17, minimize_finish_time_after_proof=False
        ),
    ).solve()
    assert result.certificate.feasibility_verified and result.certificate.scope_untruncated
    assert result.total_reward_units == result.certificate.best_bound_units == 5_800_000_000


@pytest.mark.parametrize("mode", list(CollateralMode))
def test_exact_search_matches_cp_sat_with_commitments_and_waypoints(
    now: datetime, tiny_graph: UniverseGraph, mode: CollateralMode
) -> None:
    rng = random.Random(1903)
    for case in range(60):
        # Long jumps make the one-day delivery windows bind on this small graph.
        scale = 2000 if case % 4 == 0 else 1
        items = tuple(
            replace(
                make_contract(
                    now,
                    i + 1,
                    rng.randint(101, 103),
                    rng.randint(101, 103),
                    volume=rng.randint(0, 60),
                    collateral=rng.randint(0, 90),
                    reward=rng.randint(1, 1000),
                ),
                date_expired=now
                + timedelta(seconds=rng.randint(1, 100) * scale, microseconds=case % 2),
            )
            for i in range(5)
        )
        accepted = RoutableContract.resolve(
            make_contract(now, 10, 102, 103, collateral=25, volume=20), 2, 3
        )
        active = ActiveShipment(
            accepted, now + timedelta(seconds=rng.randint(10, 80) * scale), picked=bool(case % 2)
        )
        limits = replace(
            constraints(now, horizon=rng.randint(35, 108) * scale, collateral=100, mode=mode),
            cargo_capacity_units=70,
            travel=TravelTimeModel(10 * scale, (case % 5) * scale),
            return_to_start=case % 3 == 0,
            finish_system_id=2 if case % 3 == 1 else None,
            required_system_ids=frozenset({1, 2, 3}) if case % 5 else frozenset(),
            max_simultaneous_contracts=rng.choice((None, 1, 2)),
        )
        problem = RouteProblem.from_snapshot(
            make_snapshot(now, *items),
            tiny_graph,
            limits,
            active_shipments=(active,) if case % 7 else (),
        )
        expected = optimal_reward(problem)
        engine = NativeRouteSolver(problem, tiny_graph)
        seed = engine.build_initial_route(deadline=float("inf"))
        bound = engine.compute_trip_flow_bound(
            seed, deadline=float("inf"), limit=2, seed=case, workers=1, log=False
        )
        if expected is not None:
            assert bound.status == "OPTIMAL"
            assert bound.upper_bound_units is not None and bound.upper_bound_units >= expected
        for incumbent in (None, seed):
            result = engine.maximize_reward(incumbent, 2)
            expected_outcome = (
                NativeOutcome.INFEASIBLE if expected is None else NativeOutcome.OPTIMAL
            )
            assert result.outcome is expected_outcome, case
            assert result.upper_bound_units == expected, case
            if result.candidate is None:
                assert expected == (incumbent.reward_units if incumbent else None)
                continue
            simulation = result.candidate.simulation
            replay = simulate_and_verify(
                problem, tiny_graph, simulation.visits, simulation.selected_contract_ids
            )
            assert replay.report.valid and replay.total_reward_units == expected, case

        if seed:
            # Compare duration only for the same fixed set of jobs.
            shorter, complete = engine.minimize_manifest_jumps(seed, 1)
            fixed = PickupDeliveryModel(problem.restrict_contracts(seed.selected_contract_ids))
            for selected in fixed.contract_is_selected.values():
                fixed.model.add(selected == 1)
            fixed.model.minimize(fixed.finish_time_seconds)
            solver = cp_model.CpSolver()
            solver.parameters.num_search_workers = 1
            assert solver.solve(fixed.model) == cp_model.OPTIMAL
            assert complete and shorter.simulation.finish_seconds == solver.value(
                fixed.finish_time_seconds
            )
            assert shorter.selected_contract_ids == seed.selected_contract_ids


@pytest.mark.parametrize(
    "profile, reward", [("empire_dst_rolling", 5_800_000_000), ("empire_br_rolling", 2_565_152_700)]
)
def test_rolling_empire_proofs_use_native_search(profile: str, reward: int) -> None:
    from benchmarks.run_stress import prepare_case

    graph, problem = prepare_case(profile)
    result = RouteOptimizer(
        problem,
        graph,
        config=SolverConfig(max_time_seconds=10, minimize_finish_time_after_proof=False),
    ).solve()
    assert result.certificate.solver_status == "NATIVE_OPTIMAL"
    assert result.certificate.feasibility_verified and result.certificate.scope_untruncated
    assert result.total_reward_units == result.certificate.best_bound_units == reward


def test_obligations_still_apply_when_no_optional_job_pays(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now),
        tiny_graph,
        replace(constraints(now, horizon=10), required_system_ids=frozenset({3})),
    )
    result = RouteOptimizer(problem, tiny_graph).solve()
    assert result.certificate.solver_status == "NATIVE_INFEASIBLE"
    assert not result.certificate.feasibility_verified
    assert result.certificate.best_bound_units is None


def test_expiring_pickup_can_precede_a_delivery_at_the_same_station(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    cargo = RoutableContract.resolve(
        make_contract(now, 1, 102, 101, volume=10, collateral=10, reward=50), 2, 1
    )
    urgent = replace(
        make_contract(now, 2, 101, 103, volume=10, collateral=10, reward=100),
        date_expired=now + timedelta(seconds=1),
    )
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, urgent),
        tiny_graph,
        replace(constraints(now, mode=CollateralMode.ROLLING), travel=TravelTimeModel(10, 2)),
        active_shipments=(ActiveShipment(cargo, now + timedelta(seconds=20), picked=True),),
    )
    engine = NativeRouteSolver(problem, tiny_graph)
    answer = engine.maximize_reward(None, 1)
    assert answer.outcome is NativeOutcome.OPTIMAL
    assert answer.candidate is not None
    simulation = answer.candidate.simulation
    assert simulation.visits[0] == PlannedAction(ActionKind.PICKUP, 2)
    replay = simulate_and_verify(
        problem, tiny_graph, simulation.visits, simulation.selected_contract_ids
    )
    assert replay.report.valid
    assert replay.total_reward_units == answer.upper_bound_units == 150


def test_shortening_keeps_the_manifest_and_respects_the_budget(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, *(make_contract(now, i, 101, 103, volume=40) for i in (1, 2, 3))),
        tiny_graph,
        constraints(now, horizon=100),
    )
    separate_trips = tuple(
        PlannedAction(action, cid)
        for cid in (1, 2)
        for action in (ActionKind.PICKUP, ActionKind.DELIVERY)
    )
    incumbent = VerifiedRoute.verify(problem, tiny_graph, separate_trips, (1, 2))
    assert incumbent.simulation.finish_seconds == 84
    engine = NativeRouteSolver(problem, tiny_graph)
    assert engine.minimize_manifest_jumps(incumbent, 0) == (incumbent, False)
    shorter, complete = engine.minimize_manifest_jumps(incumbent, 1)
    assert complete and shorter.simulation.finish_seconds == 44
    assert shorter.selected_contract_ids == incumbent.selected_contract_ids
    assert shorter.reward_units == incumbent.reward_units


def test_wallet_bound_matches_all_subsets_and_reserves_active_collateral(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    rng = random.Random(406)
    active = ActiveShipment(
        RoutableContract.resolve(
            make_contract(now, 99, 101, 102, volume=1, collateral=13, reward=41), 1, 2
        ),
        now + timedelta(hours=1),
        picked=True,
    )
    for _ in range(50):
        items = tuple(
            make_contract(
                now,
                i,
                101,
                102 if i % 2 else 103,
                collateral=3 * rng.randint(0, 20),
                reward=rng.randint(0, 90),
            )
            for i in range(1, 9)
        )
        problem = RouteProblem.from_snapshot(
            make_snapshot(now, *items),
            tiny_graph,
            constraints(now, collateral=94),
            active_shipments=(active,),
        )
        engine = NativeRouteSolver(problem, tiny_graph)
        bound = engine.compute_collateral_bound(1)
        if sum(item.collateral_units for item in items) <= 81:
            assert bound is None
            continue
        assert bound is not None
        ceiling, ids = bound.upper_bound_units, bound.proposed_contract_ids
        chosen = [item for item in items if item.contract_id in ids]
        assert sum(item.collateral_units for item in chosen) <= 81
        assert ceiling == 41 + sum(item.reward_units for item in chosen)
        optimum = max(
            sum(item.reward_units for i, item in enumerate(items) if mask & (1 << i))
            for mask in range(1 << len(items))
            if sum(item.collateral_units for i, item in enumerate(items) if mask & (1 << i)) <= 81
        )
        assert ceiling == 41 + optimum


def test_wallet_relaxation_declines_rolling_timeouts_and_oversized_tables(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    for mode, scale, seconds in (
        (CollateralMode.ROLLING, 1, 1),
        (CollateralMode.LOCKED, 1, 0),
        (CollateralMode.LOCKED, 10**9, 1),
    ):
        jobs = (
            make_contract(now, 1, 101, 102, collateral=60 * scale),
            make_contract(now, 2, 102, 103, collateral=60 * scale + 1),
        )
        problem = RouteProblem.from_snapshot(
            make_snapshot(now, *jobs),
            tiny_graph,
            constraints(now, collateral=100 * scale, mode=mode),
        )
        engine = NativeRouteSolver(problem, tiny_graph)
        assert engine.compute_collateral_bound(seconds) is None


def test_infeasible_wallet_proposal_does_not_prove_a_route(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    snapshot = make_snapshot(
        now,
        make_contract(now, 1, 101, 103, volume=80, collateral=50, reward=700),
        make_contract(now, 2, 101, 102, volume=80, collateral=50, reward=600),
        make_contract(now, 3, 101, 102, collateral=70, reward=100),
    )
    problem = RouteProblem.from_snapshot(
        snapshot, tiny_graph, constraints(now, horizon=45, collateral=100)
    )
    engine = NativeRouteSolver(problem, tiny_graph)
    bound = engine.compute_collateral_bound(1)
    assert bound is not None and bound.upper_bound_units == 1300
    result = RouteOptimizer(problem, tiny_graph).solve()
    assert result.certificate.feasibility_verified
    assert result.total_reward_units == result.certificate.best_bound_units == 700


def test_unproven_native_route_keeps_the_bound_without_running_the_event_model(
    now: datetime, tiny_graph: UniverseGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(
        engine: NativeRouteSolver, incumbent: VerifiedRoute | None, seconds: float, workers: int
    ) -> RewardSearchResult:
        return RewardSearchResult(engine.problem, NativeOutcome.INTERRUPTED)

    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("a supported route should not build the full event model")

    monkeypatch.setattr(NativeRouteSolver, "maximize_reward", interrupted)
    monkeypatch.setattr("tests.oracle.pickup_delivery.PickupDeliveryModel", unexpected)
    items = (make_contract(now, 1, 101, 103, volume=80), make_contract(now, 2, 101, 102, volume=80))
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, *items), tiny_graph, constraints(now, horizon=45)
    )
    plan = RouteOptimizer(
        problem, tiny_graph, config=SolverConfig(relaxation_time_seconds=0)
    ).solve()
    assert plan.certificate.feasibility_verified
    assert plan.total_reward_units == 500
    assert plan.certificate.best_bound_units == 1000
    assert plan.certificate.solver_status == "NATIVE_LIMIT"


@pytest.mark.parametrize(("horizon", "expected_reward", "finish"), [(49, 1000, 46), (50, 1500, 50)])
def test_selection_and_stop_order_charge_the_same_service_time(
    now: datetime, tiny_graph: UniverseGraph, horizon: int, expected_reward: int, finish: int
) -> None:
    # Four jumps, one delivery already aboard and one accepted pickup/delivery.
    # The waypoint costs no service time. A new contract needs four more seconds.
    deadline = now + timedelta(hours=1)
    aboard = RoutableContract.resolve(make_contract(now, 1, 101, 102), 1, 2)
    accepted = RoutableContract.resolve(make_contract(now, 2, 101, 103), 1, 3)
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 3, 102, 103)),
        tiny_graph,
        replace(
            constraints(now, horizon=horizon),
            travel=TravelTimeModel(seconds_per_jump=10, service_seconds=2),
            required_system_ids=frozenset({2}),
        ),
        active_shipments=(
            ActiveShipment(aboard, deadline, picked=True),
            ActiveShipment(accepted, deadline, picked=False),
        ),
    )
    solver = NativeRouteSolver(problem, tiny_graph)
    result = solver.maximize_reward(None, 1)
    assert result.outcome is NativeOutcome.OPTIMAL
    route = result.candidate
    assert route is not None and route.reward_units == expected_reward
    shortest, complete = solver.minimize_manifest_jumps(route, 1)
    assert complete and shortest.simulation.finish_seconds == finish


@pytest.mark.parametrize(("finish", "required"), [(-1, 7), (0, 8), (8, 8)])
def test_stop_tree_counts_only_the_links_required_by_the_finish(finish: int, required: int) -> None:
    from eve_courier_optimizer._native import IndexedRouteProblem

    # Seven distinct intermediate systems on a complete graph. Repeated visits
    # to the same system and the starting waypoint need no extra jumps.
    for budget in (required - 1, required):
        problem = IndexedRouteProblem(
            jump_distances=[[int(i != j) for j in range(11)] for i in range(11)],
            tasks=[(i, i, 0, 0, 0, budget, budget, 3) for i in (*range(8), 3)],
            finish_system=finish,
            horizon_seconds=budget,
            seconds_per_jump=1,
            service_seconds=0,
            parcel_limit=0,
            cargo_capacity=0,
            collateral_budget=0,
            rolling_collateral=False,
        )
        answer = problem.maximize_reward(-1, 1).search
        assert answer.complete
        if budget < required:
            assert answer.reward == -1 and answer.explored_states == 1
        else:
            assert answer.reward == 0 and answer.route is not None
            assert sorted(answer.route) == list(range(1, 10))


@pytest.mark.parametrize("count", [6, 7, 24, 25])
def test_stop_tree_limits_only_affect_when_impossible_routes_are_rejected(count: int) -> None:
    from eve_courier_optimizer._native import IndexedRouteProblem

    # Two distinct stops per mandatory parcel fill the tree's entire buffer
    # at 24 tasks. Every route needs exactly two jumps per parcel.
    systems = range(2 * count + 1)
    budget = 2 * count - 1
    problem = IndexedRouteProblem(
        jump_distances=[[int(i != j) for j in systems] for i in systems],
        tasks=[(2 * i + 1, 2 * i + 2, 1, 1, 0, budget, budget, 1) for i in range(count)],
        finish_system=-1,
        horizon_seconds=budget,
        seconds_per_jump=1,
        service_seconds=0,
        parcel_limit=1,
        cargo_capacity=1,
        collateral_budget=count,
        rolling_collateral=False,
    )
    answer = problem.maximize_reward(-1, 1).search
    assert answer.complete and answer.reward == -1
    assert (answer.explored_states == 1) == (7 <= count <= 24)


def test_interchangeable_parcels_need_only_one_pickup_order() -> None:
    from eve_courier_optimizer._native import IndexedRouteProblem

    # The last return jump does not fit. Trying permutations of the same
    # parcels cannot help, even when the rewards on their labels differ.
    count = 14
    budget = 2 * count
    problem = IndexedRouteProblem(
        jump_distances=[[int(i != j) for j in range(11)] for i in range(11)],
        tasks=[(1, 2, 1, 1, i, budget, budget, 1) for i in range(count)],
        finish_system=0,
        horizon_seconds=budget,
        seconds_per_jump=1,
        service_seconds=0,
        parcel_limit=1,
        cargo_capacity=1,
        collateral_budget=count,
        rolling_collateral=False,
    )
    answer = problem.maximize_reward(-1, 1).search
    assert answer.complete and answer.reward == -1
    assert answer.explored_states <= 2 * count + 1


def test_identical_lane_with_different_pickup_expiry_requires_the_urgent_job_first() -> None:
    from eve_courier_optimizer._native import IndexedRouteProblem

    problem = IndexedRouteProblem(
        jump_distances=[[0, 1], [1, 0]],
        tasks=[(0, 1, 1, 1, 9, 3, 3, 0), (0, 1, 1, 1, 8, 0, 3, 0)],
        finish_system=-1,
        horizon_seconds=3,
        seconds_per_jump=1,
        service_seconds=0,
        parcel_limit=1,
        cargo_capacity=1,
        collateral_budget=1,
        rolling_collateral=True,
    )
    answer = problem.maximize_reward(-1, 1).search
    assert answer.complete and answer.reward == 17
    assert answer.route == [2, -2, 1, -1]


def test_rejected_job_cannot_reduce_the_service_time_reserved_for_other_jobs() -> None:
    from eve_courier_optimizer._native import IndexedRouteProblem

    # The 20-point route fills all nine seconds. Beating it requires three
    # 8-point jobs, so even the first of them needs room for six services.
    problem = IndexedRouteProblem(
        jump_distances=[[abs(i - j) for j in range(11)] for i in range(11)],
        tasks=[(0, 7, 1, 1, 20, 9, 9, 0)] + [(start, 4, 1, 1, 8, 9, 9, 0) for start in range(3)],
        finish_system=-1,
        horizon_seconds=9,
        seconds_per_jump=1,
        service_seconds=1,
        parcel_limit=4,
        cargo_capacity=4,
        collateral_budget=4,
        rolling_collateral=False,
    )
    answer = problem.maximize_reward(20, 1).search
    assert answer.complete and answer.reward == 20
    # Four jumps plus six services cannot fit. Reject each cheaper job
    # at its root, without enumerating any pickup or delivery orders.
    assert answer.explored_states <= 3


@pytest.mark.parametrize(("volume", "funds"), [(6, 5), (5, 6)])
def test_smaller_jobs_can_outperform_a_higher_reward_on_the_same_lane(
    volume: int, funds: int
) -> None:
    from eve_courier_optimizer._native import IndexedRouteProblem

    # Seven seconds cover exactly three jumps and two pickup/delivery pairs.
    # Only the two cheaper jobs fit the hold and wallet together.
    problem = IndexedRouteProblem(
        jump_distances=[[0, 3], [3, 0]],
        tasks=[
            (0, 1, volume, funds, 9, 7, 7, 0),
            (0, 1, 5, 5, 8, 7, 7, 0),
            (0, 1, 5, 5, 8, 7, 7, 0),
        ],
        finish_system=-1,
        horizon_seconds=7,
        seconds_per_jump=1,
        service_seconds=1,
        parcel_limit=2,
        cargo_capacity=10,
        collateral_budget=10,
        rolling_collateral=False,
    )
    answer = problem.maximize_reward(9, 1).search
    assert answer.complete and answer.reward == 16
    assert answer.route is not None and sorted(answer.route) == [-3, -2, 2, 3]
