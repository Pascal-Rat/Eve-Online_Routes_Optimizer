from __future__ import annotations

import pickle
from dataclasses import replace
from datetime import datetime

import pytest

from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from tests.support.scenarios import make_contract, make_snapshot
from tests.support.scenarios import reward_constraints as constraints


def test_problem_owns_read_only_distances_across_subsets_and_spawn(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    problem = RouteProblem.from_snapshot(
        make_snapshot(now, make_contract(now, 1, 101, 103)), tiny_graph, constraints(now)
    )
    supplied = dict(problem.jump_matrix)
    owned = replace(problem, jump_matrix=supplied)
    supplied[1, 3] = 999
    assert owned.jump_matrix[1, 3] == 2
    subset = owned.restrict_contracts(())
    with pytest.raises(TypeError):
        subset.jump_matrix[1, 3] = 999  # type: ignore[index]  # pyright: ignore[reportIndexIssue]
    restored = pickle.loads(pickle.dumps(owned))
    assert restored == owned
    assert restored.jump_matrix[1, 3] == 2
    with pytest.raises(TypeError):
        restored.jump_matrix[1, 3] = 999


def test_a_restricted_proof_only_covers_the_retained_contracts(
    now: datetime, tiny_graph: UniverseGraph
) -> None:
    from eve_courier_optimizer.optimization import RouteOptimizer

    problem = RouteProblem.from_snapshot(
        make_snapshot(
            now,
            make_contract(now, 1, 101, 102, reward=100),
            make_contract(now, 2, 101, 102, reward=1000),
        ),
        tiny_graph,
        constraints(now),
    )
    assert problem.restrict_contracts((2, 1)) is problem
    assert RouteOptimizer(problem, tiny_graph).solve().total_reward_units == 1100
    subset = problem.restrict_contracts((1,))
    result = RouteOptimizer(subset, tiny_graph).solve()
    assert result.total_reward_units == 100 and result.certificate.independent_reference_verified
    assert not result.certificate.scope_untruncated
    assert subset.scope.eligible_contracts == 1
    assert "truncated" in result.certificate.claim
    empty = subset.restrict_contracts(())
    assert dict(empty.scope.heuristic_reductions) == {"restricted_selection": 2}
    assert problem.scope.is_untruncated
