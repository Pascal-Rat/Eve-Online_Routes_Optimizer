from __future__ import annotations

import math
import random
from collections.abc import Sized
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import cast
from unittest.mock import Mock

import pytest
from ortools.sat.python import cp_model

# OR-Tools 9.15 omits repeated-proto property types; these reads only require len().
from eve_courier_optimizer.domain import (
    ActionKind,
    ActiveShipment,
    CollateralMode,
    PlannedAction,
    PlannedWaypoint,
    ProofStatus,
    TravelTimeModel,
)
from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig
from eve_courier_optimizer.optimization.native_route_solver import NativeRouteSolver
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.exhaustive_optimum import solve_exhaustively
from eve_courier_optimizer.verification.route_replay import VerifiedRoute, simulate_and_verify
from tests.oracle.pickup_delivery import PickupDeliveryModel
from tests.oracle.system_tour import SystemTourModel
from tests.support.scenarios import make_contract, make_snapshot
from tests.support.scenarios import reward_constraints as constraints


def test_transport_bounds_preserve_random_exact_optima(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    rng = random.Random(291)
    for case in range(40):
        contracts = tuple(
            make_contract(
                now,
                i + 1,
                rng.choice((101, 102, 103)),
                rng.choice((101, 102, 103)),
                volume=rng.randint(10, 60),
                collateral=rng.randint(10, 90),
                reward=rng.randint(1, 1000),
            )
            for i in range(5)
        )
        route = replace(
            constraints(now, horizon=rng.randint(40, 140)),
            cargo_capacity_units=rng.randint(20, 100),
            collateral_budget_units=rng.randint(100, 400),
            travel=TravelTimeModel(10, rng.choice((0, 1, 2))),
            return_to_start=case % 3 == 0,
            finish_system_id=3 if case % 3 == 1 else None,
            max_simultaneous_contracts=rng.choice((None, 1, 2)),
        )
        problem = RouteProblem.from_snapshot(make_snapshot(now, *contracts), tiny_graph, route)
        optimum = solve_exhaustively(problem).objective_units
        bound = SystemTourModel(problem).solve(max_time_seconds=2)
        assert optimum is not None
        assert bound.upper_bound_units is not None and bound.upper_bound_units >= optimum


def test_resource_work_preserves_rolling_and_active_shipments(
    now: datetime,
    tiny_graph: UniverseGraph,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rng = random.Random(55)
    for case in range(12):
        contracts = tuple(
            make_contract(
                now,
                i + 1,
                rng.choice((101, 102, 103)),
                rng.choice((101, 102, 103)),
                volume=rng.randint(5, 30),
                collateral=rng.randint(10, 80),
                reward=rng.randint(10, 100),
            )
            for i in range(5)
        )
        route = replace(
            constraints(now, horizon=90, mode=CollateralMode.ROLLING),
            cargo_capacity_units=40,
            collateral_budget_units=100,
            return_to_start=case % 2 == 0,
            finish_system_id=3 if case % 2 else None,
            required_system_ids=frozenset({2}),
            max_simultaneous_contracts=2,
        )
        snapshot = make_snapshot(now, *contracts)
        resolved = RouteProblem.from_snapshot(snapshot, tiny_graph, route).contracts[0]
        active = (ActiveShipment(resolved, now + timedelta(seconds=80), picked=case % 2 == 0),)
        problem = RouteProblem.from_snapshot(snapshot, tiny_graph, route, active_shipments=active)
        with monkeypatch.context() as patch:
            patch.setattr(
                "tests.oracle.pickup_delivery.add_resource_work_bounds", Mock(return_value=0)
            )
            oracle = PickupDeliveryModel(problem)
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        status = solver.solve(oracle.model)
        bound = NativeRouteSolver(problem, tiny_graph).compute_trip_flow_bound(
            None, deadline=math.inf, limit=3, seed=case, workers=1, log=False
        )
        result = RouteOptimizer(problem, tiny_graph).solve()
        if status == cp_model.INFEASIBLE:
            assert result.certificate.status is ProofStatus.PROVEN_INFEASIBLE
        else:
            assert status == cp_model.OPTIMAL
            optimum = solver.value(oracle.total_reward_units)
            assert result.total_reward_units == optimum
            assert bound.upper_bound_units is not None and bound.upper_bound_units >= optimum


def test_capacity_work_tightens_loop_bound(now: datetime, tiny_graph: UniverseGraph) -> None:
    contracts = tuple(
        make_contract(now, i + 1, 101, 103, volume=40, collateral=1, reward=100) for i in range(20)
    )
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, *contracts), tiny_graph, constraints(now, horizon=100)
    )
    relaxed = SystemTourModel(problem).solve(max_time_seconds=2)
    # Two loaded outward jumps and an empty return per batch; service is also paid.
    assert relaxed.upper_bound_units == 400  # Two batches of two indivisible parcels.


def test_asymmetric_metric_keeps_valid_reverse_transport(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, *(make_contract(now, i, 103, 101, volume=40) for i in (1, 2))),
        tiny_graph,
        constraints(now, horizon=125),
    )
    # Directed line: outward edges cost five jumps, return edges cost one. Both parcels fit
    # one 124-second loop. A symmetric negative-potential inequality would incorrectly cut it.
    directed = {(s, d): (5 * (d - s) if d >= s else s - d) for s in (1, 2, 3) for d in (1, 2, 3)}
    problem = replace(problem, jump_matrix=directed)
    optimum = solve_exhaustively(problem).objective_units
    bound = SystemTourModel(problem).solve(max_time_seconds=2)
    assert optimum == sum(item.reward_units for item in problem.contracts)
    assert bound.upper_bound_units == optimum


@pytest.mark.parametrize("parcel_limit, expected_reward", [(None, 200), (1, 100)])
def test_insertion_uses_shared_haul_and_respects_capacity(
    now: datetime, tiny_graph: UniverseGraph, parcel_limit: int | None, expected_reward: int
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(
            now, *(make_contract(now, i, 101, 103, volume=40, reward=100) for i in range(1, 5))
        ),
        tiny_graph,
        replace(constraints(now, horizon=50), max_simultaneous_contracts=parcel_limit),
    )
    incumbent = NativeRouteSolver(problem, tiny_graph).build_initial_route()
    assert incumbent is not None
    assert incumbent.simulation.report.valid and incumbent.reward_units == expected_reward


def test_complete_hints_are_feasible_with_waypoints_and_resources(
    now: datetime,
    tiny_graph: UniverseGraph,
) -> None:
    contracts = (make_contract(now, 1, 101, 102), make_contract(now, 2, 102, 103))
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, *contracts),
        tiny_graph,
        replace(
            constraints(now, mode=CollateralMode.ROLLING),
            required_system_ids=frozenset({2}),
            max_simultaneous_contracts=1,
        ),
    )
    incumbent = NativeRouteSolver(problem, tiny_graph).build_initial_route()
    assert incumbent is not None and incumbent.simulation.report.valid
    route = PickupDeliveryModel(problem)
    route.install_incumbent(incumbent)
    tour = SystemTourModel(problem)
    tour.install_incumbent(incumbent)
    for model in (route.model, tour.model):
        assert len(model.proto.solution_hint.vars) == len(cast(Sized, model.proto.variables))  # pyright: ignore[reportUnknownMemberType]
        solver = cp_model.CpSolver()
        solver.parameters.fix_variables_to_their_hinted_value = True
        assert solver.solve(model) == cp_model.OPTIMAL


def test_tiny_budget_preserves_verified_incumbent(now: datetime, tiny_graph: UniverseGraph) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, *(make_contract(now, i + 1, 101, 103) for i in range(6))),
        tiny_graph,
        replace(constraints(now, horizon=50), cargo_capacity_units=10),
    )
    result = RouteOptimizer(
        problem,
        tiny_graph,
        config=SolverConfig(max_time_seconds=1e-8, minimize_finish_time_after_proof=False),
    ).solve()
    assert result.certificate.feasibility_verified
    assert result.total_reward_units > 0
    assert result.certificate.status is ProofStatus.FEASIBLE_NOT_PROVEN
    assert result.certificate.best_bound_units is not None
    assert result.certificate.best_bound_units > result.total_reward_units


@pytest.mark.parametrize("count", [2, 20])
def test_seed_reward_proof_still_refines_duration(
    now: datetime, tiny_graph: UniverseGraph, count: int
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(
            now,
            *(make_contract(now, i + 1, 101, 103, volume=40, collateral=100) for i in range(count)),
        ),
        tiny_graph,
        constraints(now, horizon=100, collateral=200),
    )
    result = RouteOptimizer(
        problem,
        tiny_graph,
        config=SolverConfig(
            max_time_seconds=5,
            secondary_time_seconds=2,
        ),
    ).solve()
    # The trivial ceiling (small case) or trip flow bound proves maximum reward.
    # Refinement shares the remaining overall allowance and keeps the 44-second loop.
    assert result.certificate.status is ProofStatus.PROVEN_OPTIMAL
    assert result.certificate.feasibility_verified
    assert result.finish_seconds == 44


def test_duration_search_cannot_replace_a_faster_verified_incumbent(
    now: datetime, tiny_graph: UniverseGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(
            now,
            *(make_contract(now, i + 1, 101, 103, volume=40, collateral=100) for i in range(20)),
        ),
        tiny_graph,
        constraints(now, horizon=100, collateral=200),
    )
    incumbent = NativeRouteSolver(problem, tiny_graph).build_initial_route()
    assert incumbent is not None and incumbent.simulation.finish_seconds == 44
    sequential = tuple(
        PlannedAction(action, cid)
        for cid in incumbent.selected_contract_ids
        for action in (ActionKind.PICKUP, ActionKind.DELIVERY)
    )
    slower = simulate_and_verify(problem, tiny_graph, sequential, incumbent.selected_contract_ids)
    assert slower.report.valid and slower.finish_seconds == 84
    monkeypatch.setattr(
        NativeRouteSolver,
        "minimize_manifest_jumps",
        Mock(return_value=(VerifiedRoute(slower), True)),
    )
    result = RouteOptimizer(problem, tiny_graph, config=SolverConfig(max_time_seconds=5)).solve()
    assert result.certificate.status is ProofStatus.PROVEN_OPTIMAL
    assert result.total_reward_units == incumbent.simulation.total_reward_units
    assert result.finish_seconds == 44


def test_reconstruction_replaces_blocking_choice_and_preserves_waypoints(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(
            now,
            make_contract(now, 1, 101, 101, collateral=100, reward=600),
            *(
                make_contract(now, i, 101, 103, volume=40, collateral=50, reward=500)
                for i in (2, 3)
            ),
        ),
        tiny_graph,
        replace(constraints(now, horizon=80, collateral=100), required_system_ids=frozenset({2})),
    )
    visits = (
        PlannedAction(ActionKind.PICKUP, 1),
        PlannedAction(ActionKind.DELIVERY, 1),
        PlannedWaypoint(2),
    )
    seed = VerifiedRoute.verify(problem, tiny_graph, visits, (1,))
    assert seed.reward_units == 600
    builder = NativeRouteSolver(problem, tiny_graph)
    improved = builder.improve_route(seed, (2, 3), ceiling=1000, seed=1, deadline=math.inf)
    assert improved and improved.reward_units == 1000
    assert improved.selected_contract_ids == (2, 3)
    assert PlannedWaypoint(2) in improved.simulation.visits
    assert builder.improve_route(improved, (1,), ceiling=1100, seed=1, deadline=0) == improved


@pytest.mark.parametrize("picked", [False, True])
@pytest.mark.parametrize("mode", [CollateralMode.ROLLING, CollateralMode.LOCKED])
def test_initial_route_honours_active_load_and_reuses_only_released_funds(
    now: datetime, tiny_graph: UniverseGraph, picked: bool, mode: CollateralMode
) -> None:
    from eve_courier_optimizer.domain import RoutableContract

    accepted = RoutableContract.resolve(
        make_contract(now, 1, 102, 103, volume=80, collateral=100), 2, 3
    )
    shipment = ActiveShipment(accepted, deadline=now + timedelta(seconds=30), picked=picked)
    job = make_contract(now, 2, 103, 101, volume=80, collateral=100)
    p = RouteProblem.from_snapshot(
        make_snapshot(now, job),
        tiny_graph,
        replace(
            constraints(now, collateral=100, mode=mode, horizon=100), max_simultaneous_contracts=1
        ),
        active_shipments=(shipment,),
    )
    route = NativeRouteSolver(p, tiny_graph).build_initial_route()
    assert route is not None and route.simulation.report.valid
    assert route.selected_contract_ids == ((2,) if mode == CollateralMode.ROLLING else ())
    expected = [] if picked else [PlannedAction(ActionKind.PICKUP, 1)]
    expected.append(PlannedAction(ActionKind.DELIVERY, 1))
    if mode == CollateralMode.ROLLING:
        expected.extend(
            [PlannedAction(ActionKind.PICKUP, 2), PlannedAction(ActionKind.DELIVERY, 2)]
        )
    assert route.simulation.visits == tuple(expected)


@dataclass(frozen=True)
class RepairScenario:
    solver: NativeRouteSolver
    indexed: Mock
    incumbent: VerifiedRoute
    original: VerifiedRoute


@pytest.fixture
def repair_case(
    now: datetime, tiny_graph: UniverseGraph, monkeypatch: pytest.MonkeyPatch
) -> RepairScenario:
    problem = RouteProblem.from_snapshot(
        make_snapshot(
            now,
            *(make_contract(now, i, 101, 101, reward=40 - 10 * i) for i in (1, 2, 3)),
        ),
        tiny_graph,
        constraints(now, horizon=80),
    )

    def route(contract: int) -> VerifiedRoute:
        visits = (
            PlannedAction(ActionKind.PICKUP, contract),
            PlannedAction(ActionKind.DELIVERY, contract),
        )
        return VerifiedRoute.verify(problem, tiny_graph, visits, (contract,))

    solver = NativeRouteSolver(problem, tiny_graph)
    monkeypatch.setattr("os.cpu_count", lambda: 3)
    indexed = Mock()
    monkeypatch.setattr(solver.native, "indexed", indexed)
    return RepairScenario(solver, indexed, incumbent=route(2), original=route(3))


def test_parallel_repair_can_improve_from_the_lower_paying_original(
    repair_case: RepairScenario,
) -> None:
    def repair(
        visits: list[int], preferred: list[int], ceiling: int, seed: int, seconds: float
    ) -> list[int]:
        assert 0 < seconds <= 86400
        return [1, -1] if visits == [3, -3] else visits

    repair_case.indexed.improve_route.side_effect = repair
    best = repair_case.solver.improve_route(
        repair_case.incumbent,
        (),
        ceiling=60,
        seed=47,
        deadline=math.inf,
        workers=4,
        starting_route=repair_case.original,
    )
    assert best is not None and best.reward_units == 30
    calls = repair_case.indexed.improve_route.call_args_list
    assert sorted((c.args[0], c.args[3]) for c in calls) == [
        ([2, -2], 47),
        ([2, -2], 48),
        ([3, -3], 47),
    ]


def test_single_worker_starts_from_the_incumbent_and_keeps_it_over_a_worse_route(
    repair_case: RepairScenario,
) -> None:
    repair_case.indexed.improve_route.return_value = [3, -3]
    best = repair_case.solver.improve_route(
        repair_case.incumbent,
        (),
        ceiling=60,
        seed=47,
        deadline=math.inf,
        starting_route=repair_case.original,
    )
    assert best is repair_case.incumbent
    repair_case.indexed.improve_route.assert_called_once()
    assert repair_case.indexed.improve_route.call_args.args[0] == [2, -2]


def test_repair_replays_every_changed_route_even_after_an_improvement(
    repair_case: RepairScenario,
) -> None:
    repair_case.indexed.improve_route.side_effect = [[1, -1], [-3, 3]]
    with pytest.raises(RuntimeError, match="failed independent verification"):
        repair_case.solver.improve_route(
            repair_case.incumbent, (), ceiling=60, seed=47, deadline=math.inf, workers=2
        )


def test_repair_skips_native_work_when_the_deadline_expires_before_dispatch(
    repair_case: RepairScenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks = iter([1.0, 2.0])
    monkeypatch.setattr("time.perf_counter", lambda: next(ticks))
    best = repair_case.solver.improve_route(
        repair_case.incumbent,
        (),
        ceiling=60,
        seed=47,
        deadline=2.0,
    )
    assert best is repair_case.incumbent
    repair_case.indexed.improve_route.assert_not_called()
