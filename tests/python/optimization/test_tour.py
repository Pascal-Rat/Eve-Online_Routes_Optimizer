"""Cross-check production C++ bounds against both independent CP-SAT models."""

from dataclasses import replace
from datetime import datetime
from math import inf

import pytest

from benchmarks.run_generalization import prepare_generated_case
from eve_courier_optimizer.domain import TravelTimeModel
from eve_courier_optimizer.optimization.search.native import NativeSearch
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import simulate_and_verify
from tests.oracle.system_tour import SystemTourModel
from tests.support.scenarios import make_contract, make_snapshot
from tests.support.scenarios import reward_constraints as constraints


@pytest.mark.parametrize("seed", [9302, 9304, 9305, 9307, 9310])
def test_native_tour_matches_independent_rolling_bound(seed: int) -> None:
    _, graph, p = prepare_generated_case(seed)
    engine = NativeSearch.prepare(p, graph)
    route = engine.construct()
    assert route is not None
    oracle = SystemTourModel(p)
    oracle.install_incumbent(route)
    reference = oracle.solve(max_time_seconds=5, random_seed=47)
    answer = engine.system_bound(route, deadline=inf, limit=5, seed=47, workers=1, log=False)
    assert reference.status_name == answer.status_name == "OPTIMAL"
    assert reference.upper_bound_units == answer.upper_bound_units
    jobs = {j.contract_id: j.reward_units for j in p.contracts}
    assert (
        p.committed_reward_units + sum(jobs[engine.contracts[i]] for i in answer.proposal)
        == answer.upper_bound_units
    )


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
    engine = NativeSearch.prepare(p, tiny_graph)
    bound = engine.system_bound(None, deadline=inf, limit=2, seed=1, workers=1, log=False)
    assert bound.upper_bound_units == expected


def test_bad_proposal_index_is_rejected_before_native_access(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    from eve_courier_optimizer._bounds import bound_tour

    p = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 103)), tiny_graph, constraints(now)
    )
    engine = NativeSearch.prepare(p, tiny_graph)
    for code in (0, -(2**31), 2):
        with pytest.raises(ValueError, match="invalid incumbent"):
            bound_tour(engine.engine, [code], 1, 1, 1, False)


def test_replay_rejects_nonexistent_shortcut(
    now: datetime, tiny_graph: UniverseGraph, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 103)), tiny_graph, constraints(now)
    )
    seed = NativeSearch.prepare(p, tiny_graph).construct()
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
    engine = NativeSearch.prepare(replace(p, jump_matrix=directed), tiny_graph)
    assert engine.batches(None, 1) is None
    optimum = sum(job.reward_units for job in p.contracts)
    assert engine.exact(None, 1).upper_bound_units == optimum
    answer = engine.system_bound(None, deadline=inf, limit=2, seed=1, workers=1, log=False)
    assert answer.upper_bound_units == optimum


def test_native_search_keeps_system_indices_beyond_the_memoization_key() -> None:
    from eve_courier_optimizer._native import Problem

    problem = Problem(
        distance=[[abs(i - j) for i in range(257)] for j in range(257)],
        jobs=[(256, 0, 1, 1, 100, 520, 520, 0)],
        finish=0,
        horizon=520,
        jump=1,
        service=1,
        parcels=1,
        cargo=1,
        collateral=1,
        rolling=False,
    )
    complete, reward, route, _ = problem.exact(-1, 1)
    assert complete and reward == 100 and route == [1, -1]
