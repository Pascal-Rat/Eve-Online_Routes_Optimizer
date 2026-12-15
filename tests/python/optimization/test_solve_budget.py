from __future__ import annotations

from datetime import datetime
from typing import Never

import pytest

from eve_courier_optimizer.domain import ProofStatus
from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig
from eve_courier_optimizer.optimization.native_route_solver import NativeRouteSolver
from eve_courier_optimizer.optimization.solver_config import SolveBudget
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.exhaustive_optimum import solve_exhaustively
from eve_courier_optimizer.verification.route_replay import VerifiedRoute
from tests.support.scenarios import make_contract, make_snapshot
from tests.support.scenarios import optimizer_constraints as constraints


def test_budget_uses_one_deadline_and_caps_each_phase(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [100.0]
    monkeypatch.setattr("time.perf_counter", lambda: clock[0])
    budget = SolveBudget(10)
    assert budget.remaining(20) == 10
    assert budget.initial_repair_deadline() == 102.5
    assert budget.exact_search_seconds(20) == 5
    assert budget.exact_search_seconds(2) == 8
    assert budget.exact_search_seconds(0) == 10
    clock[0] += 7
    assert budget.remaining(20) == 3
    assert budget.remaining(2) == 2
    clock[0] += 4
    assert budget.expired() and budget.remaining() == 0
    assert SolveBudget(None).remaining(20) == 20


def test_expiration_after_construction_keeps_incumbent_and_skips_later_search(
    now: datetime, tiny_graph: UniverseGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, *(make_contract(now, i, 101, 103) for i in range(1, 21))),
        tiny_graph,
        constraints(now, horizon=50, collateral=100),
    )
    incumbent = NativeRouteSolver.from_problem(problem, tiny_graph).build_initial_route()
    assert incumbent is not None
    clock = [100.0]
    monkeypatch.setattr("time.perf_counter", lambda: clock[0])

    def build_initial_route(builder: NativeRouteSolver, *, deadline: float) -> VerifiedRoute:
        assert deadline == 110
        clock[0] = 111
        return incumbent

    def forbidden(*args: object, **kwargs: object) -> Never:
        raise AssertionError("an expired solve started another search phase")

    monkeypatch.setattr(NativeRouteSolver, "build_initial_route", build_initial_route)
    monkeypatch.setattr(NativeRouteSolver, "maximize_reward", forbidden)
    monkeypatch.setattr(NativeRouteSolver, "compute_trip_flow_bound", forbidden)
    result = RouteOptimizer(problem, tiny_graph, config=SolverConfig(max_time_seconds=10)).solve()
    assert result.total_reward_units == incumbent.simulation.total_reward_units
    assert result.certificate.feasibility_verified
    assert result.certificate.status is ProofStatus.FEASIBLE_NOT_PROVEN
    assert result.certificate.solver_status == "TIME_LIMIT"


def test_expired_independent_reference_does_not_claim_completion(
    now: datetime,
    tiny_graph: UniverseGraph,
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 103)), tiny_graph, constraints(now)
    )
    assert not solve_exhaustively(problem, deadline=0).complete


def test_expired_tour_does_not_report_default_zero(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, *(make_contract(now, cid, 101, 103) for cid in (1, 2))),
        tiny_graph,
        constraints(now, collateral=100),
    )
    native = NativeRouteSolver.from_problem(problem, tiny_graph)
    result = native.compute_trip_flow_bound(
        native.build_initial_route(), deadline=0, limit=1, seed=0, workers=1, log=False
    )
    assert result.status_name == "UNKNOWN" and result.upper_bound_units is None
    assert not result.proposed_task_indices and result.wall_time_seconds == 0


def test_trivial_reward_proof_skips_other_searches(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 103)), tiny_graph, constraints(now)
    )
    result = RouteOptimizer(
        problem,
        tiny_graph,
        config=SolverConfig(minimize_finish_time_after_proof=False, independent_reference_limit=0),
    ).solve()
    assert result.certificate.status is ProofStatus.PROVEN_OPTIMAL
    assert result.certificate.solver_status == "TRIVIAL_BOUND_MATCHED"
    assert result.certificate.compact_search_seconds == 0
    assert result.certificate.system_relaxation_status is None


def test_trace_records_each_proof_once_and_resets_between_solves(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, *(make_contract(now, i, 101, 103) for i in range(1, 4))),
        tiny_graph,
        constraints(now, horizon=50, collateral=1000),
    )
    optimizer = RouteOptimizer(problem, tiny_graph)
    for _ in range(2):
        result = optimizer.solve()
        steps = optimizer.steps
        assert steps[0].phase == "construct"
        assert sum(step.phase == "construct" for step in steps) == 1
        assert all(step.seconds >= 0 for step in steps)
        assert steps[0].ceiling == 1500
        assert steps[-1].reward == steps[-1].ceiling == result.total_reward_units == 1000
        assert sum(step.seconds for step in steps) <= result.certificate.wall_time_seconds
        assert result.certificate.system_relaxation_status is None


def test_unsupported_trip_flow_gives_exact_search_the_whole_budget(
    now: datetime, tiny_graph: UniverseGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from eve_courier_optimizer.domain import CollateralMode
    from eve_courier_optimizer.optimization.native_route_solver import RewardSearchResult

    problem = RouteProblem.from_snapshot(
        make_snapshot(now, *(make_contract(now, i, 101, 102, reward=1 << 52) for i in (1, 2))),
        tiny_graph,
        constraints(now, mode=CollateralMode.ROLLING, cargo=10, horizon=30),
    )
    monkeypatch.setattr("time.perf_counter", lambda: 100.0)
    interrupted = Mock(return_value=RewardSearchResult(None, None, (), (), False, 0, 0.0))
    monkeypatch.setattr(NativeRouteSolver, "maximize_reward", interrupted)
    monkeypatch.setattr(
        NativeRouteSolver, "compute_trip_flow_bound", Mock(side_effect=AssertionError)
    )
    optimizer = RouteOptimizer(problem, tiny_graph, config=SolverConfig(max_time_seconds=2))
    result = optimizer.solve()
    assert interrupted.call_args.args[1] == 2
    assert result.certificate.solver_status == "NATIVE_LIMIT"
    assert result.certificate.system_relaxation_status is None
    assert "objective precision" in optimizer.steps[0].detail
