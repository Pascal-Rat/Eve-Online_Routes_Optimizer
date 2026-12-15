"""Cross-check production C++ bounds against both independent CP-SAT models."""

from dataclasses import replace
from datetime import datetime, timedelta
from math import inf

import pytest

from benchmarks.run_generalization import prepare_generated_case
from eve_courier_optimizer.domain import CollateralMode, TravelTimeModel
from eve_courier_optimizer.optimization.native_route_solver import NativeRouteSolver
from eve_courier_optimizer.optimization.search_evidence import NativeOutcome
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import simulate_and_verify
from tests.oracle.system_tour import SystemTourModel
from tests.support.scenarios import make_contract, make_snapshot
from tests.support.scenarios import reward_constraints as constraints


@pytest.mark.parametrize(
    ("seed", "optimum"), [(9302, 6831), (9304, 9995), (9305, 13388), (9307, 10600), (9310, 9676)]
)
def test_repeated_trips_tighten_the_independent_tour_bound(seed: int, optimum: int) -> None:
    _, graph, p = prepare_generated_case(seed)
    engine = NativeRouteSolver(p, graph)
    route = engine.build_initial_route()
    assert route is not None
    oracle = SystemTourModel(p)
    oracle.install_incumbent(route)
    reference = oracle.solve(max_time_seconds=5, random_seed=47)
    answer = engine.compute_trip_flow_bound(
        route, deadline=inf, limit=5, seed=47, workers=1, log=False
    )
    assert reference.status_name == "OPTIMAL" and reference.upper_bound_units is not None
    assert answer.status in {"FEASIBLE", "OPTIMAL"}
    assert answer.upper_bound_units is not None
    assert optimum <= answer.upper_bound_units <= reference.upper_bound_units
    jobs = {j.contract_id: j.reward_units for j in p.contracts}
    proposal = p.committed_reward_units + sum(jobs[cid] for cid in answer.proposed_contract_ids)
    assert proposal <= answer.upper_bound_units
    if answer.status == "OPTIMAL":
        assert proposal == answer.upper_bound_units


@pytest.mark.parametrize(("horizon", "expected"), [(3, 200), (4, 300)])
def test_whole_return_trips_limit_cargo(
    now: datetime, tiny_graph: UniverseGraph, horizon: int, expected: int
) -> None:
    p = RouteProblem.from_snapshot(
        make_snapshot(
            now, *(make_contract(now, i, 101, 102, volume=40, reward=100) for i in (1, 2, 3))
        ),
        tiny_graph,
        replace(constraints(now, horizon=horizon), travel=TravelTimeModel(1, 0)),
    )
    engine = NativeRouteSolver(p, tiny_graph)
    bound = engine.compute_trip_flow_bound(
        None, deadline=inf, limit=2, seed=1, workers=1, log=False
    )
    assert bound.upper_bound_units == expected


def test_invalid_incumbent_visit_is_rejected_before_native_access(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    from eve_courier_optimizer._bounds import compute_trip_flow_bound

    p = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 103)), tiny_graph, constraints(now)
    )
    engine = NativeRouteSolver(p, tiny_graph)
    for code in (0, -(2**31), 2):
        with pytest.raises(ValueError, match="invalid incumbent"):
            compute_trip_flow_bound(engine.native.indexed, [code], 1, 1, 1, False, [])


def test_replay_rejects_nonexistent_shortcut(
    now: datetime, tiny_graph: UniverseGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 103)), tiny_graph, constraints(now)
    )
    seed = NativeRouteSolver(p, tiny_graph).build_initial_route()
    assert seed and seed.selected_contract_ids == (1,)
    original = tiny_graph.shortest_path

    def shortcut(a: int, b: int, policy: object) -> tuple[int, ...] | None:
        if (a, b) == (1, 3):
            return (1, 3)
        return original(a, b, p.constraints.security)

    monkeypatch.setattr(tiny_graph, "shortest_path", shortcut)
    replay = simulate_and_verify(p, tiny_graph, seed.simulation.visits, seed.selected_contract_ids)
    assert "route contains a missing or prohibited gate" in replay.report.violations


def test_directed_return_cost_does_not_remove_a_feasible_haul(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    p = RouteProblem.from_snapshot(
        make_snapshot(now, *(make_contract(now, i, 103, 101, volume=40) for i in (1, 2))),
        tiny_graph,
        constraints(now, horizon=125),
    )
    directed = {(s, d): 5 * (d - s) if d >= s else s - d for s in (1, 2, 3) for d in (1, 2, 3)}
    engine = NativeRouteSolver(replace(p, jump_matrix=directed), tiny_graph)
    assert engine.solve_single_lane(None, 1) is None
    optimum = sum(job.reward_units for job in p.contracts)
    assert engine.maximize_reward(None, 1).upper_bound_units == optimum
    answer = engine.compute_trip_flow_bound(
        None, deadline=inf, limit=2, seed=1, workers=1, log=False
    )
    assert answer.upper_bound_units == optimum


def test_native_search_keeps_system_indices_beyond_the_memoization_key() -> None:
    from eve_courier_optimizer._native import IndexedRouteProblem

    problem = IndexedRouteProblem(
        jump_distances=[[abs(i - j) for i in range(257)] for j in range(257)],
        tasks=[(256, 0, 1, 1, 100, 520, 520, 0)],
        finish_system=0,
        horizon_seconds=520,
        seconds_per_jump=1,
        service_seconds=1,
        parcel_limit=1,
        cargo_capacity=1,
        collateral_budget=1,
        rolling_collateral=False,
    )
    exact = problem.maximize_reward(-1, 1)
    result = exact.search
    assert result.complete and result.reward == 100 and result.route == [1, -1]


def test_rejected_group_closes_gap_left_by_pairwise_checks(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    from eve_courier_optimizer._bounds import compute_trip_flow_bound

    # Each pickup takes one second. Any two fit before expiry, all three cannot.
    jobs = [
        replace(
            make_contract(now, i, 101, 102, reward=100), date_expired=now + timedelta(seconds=2)
        )
        for i in range(1, 4)
    ]
    p = RouteProblem.from_snapshot(
        make_snapshot(now, *jobs), tiny_graph, constraints(now, mode=CollateralMode.ROLLING)
    )
    native = NativeRouteSolver(p, tiny_graph)
    exact = native.maximize_reward(None, 1)
    assert exact.outcome is NativeOutcome.OPTIMAL
    assert exact.candidate is not None and exact.candidate.reward_units == 200
    before = compute_trip_flow_bound(native.native.indexed, None, 1, 1, 1, False, [])
    after = compute_trip_flow_bound(native.native.indexed, None, 1, 1, 1, False, [[0, 1, 2]])
    assert before.pairs == 0 and before.upper_bound_units == 300
    assert after.upper_bound_units == exact.candidate.reward_units
    with pytest.raises(ValueError, match="invalid rejected job"):
        compute_trip_flow_bound(native.native.indexed, None, 1, 1, 1, False, [[3]])
