from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

import pytest

from eve_courier_optimizer.application.planner import CourierPlanner
from eve_courier_optimizer.domain import SecurityPolicy
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from tests.support.scenarios import make_contract, make_snapshot, optimizer_constraints


@pytest.mark.parametrize("cap", [None, 1])
def test_ranking_matches_preparation_without_building_a_matrix(
    now: datetime, tiny_graph: UniverseGraph, monkeypatch: pytest.MonkeyPatch, cap: int | None
) -> None:
    snapshot = make_snapshot(
        now,
        make_contract(now, 1, 102, 103),
        make_contract(now, 2, 102, 101, reward=700),
        make_contract(now, 3, 103, 101, volume=21),
        make_contract(now, 4, 104, 101),
        make_contract(now, 5, 105, 101),
    )
    constraints = optimizer_constraints(now)
    problem = RouteProblem.from_snapshot(snapshot, tiny_graph, constraints, max_candidates=cap)

    queries: list[tuple[int, set[int]]] = []
    distances = tiny_graph.distances_from

    def trace(source: int, targets: Iterable[int], policy: SecurityPolicy) -> dict[int, int]:
        requested = set(targets)
        queries.append((source, requested))
        return distances(source, requested, policy)

    def fail(*args: object, **kwargs: object) -> None:
        pytest.fail("ranking built the optimizer's full distance matrix")

    monkeypatch.setattr(tiny_graph, "jump_matrix", fail)
    monkeypatch.setattr(tiny_graph, "distances_from", trace)
    pool = CourierPlanner(tiny_graph).rank(snapshot, constraints, max_candidates=cap)

    # The oversized job never needs an approach. The isolated island needs no onward search.
    assert queries == [(1, {2, 5}), (2, {1, 3})]
    assert pool.scope == problem.scope
    assert pool.scores == problem.scores
    assert pool.rank_contracts() == problem.rank_contracts()
    assert [s.contract.contract_id for s in pool.rank_contracts()] == [2, 1][:cap]
    assert pool.scope.is_untruncated == (cap is None)
