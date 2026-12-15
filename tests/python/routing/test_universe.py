from __future__ import annotations

import shutil
from datetime import datetime
from importlib.resources import files
from pathlib import Path

import pytest

from eve_courier_optimizer.domain import SecurityBand, SecurityPolicy, ThreatCategory
from eve_courier_optimizer.routing.universe import UniverseGraph, load_bundled_graph


@pytest.mark.parametrize("name", ["space here", "has#hash", "has?query", "has%20escape", "étoiles"])
def test_sqlite_filename_is_a_literal_path(tmp_path: Path, name: str) -> None:
    # Use the actual bundled resource name, which is part of the package contract.
    from eve_courier_optimizer.routing.universe import DEFAULT_SDE_RESOURCE

    source = files("eve_courier_optimizer").joinpath(DEFAULT_SDE_RESOURCE)
    directory = tmp_path / name
    directory.mkdir()
    target = directory / "universe.sqlite3"
    with source.open("rb") as incoming, target.open("wb") as outgoing:
        shutil.copyfileobj(incoming, outgoing)
    before = target.read_bytes()
    graph = UniverseGraph.from_sqlite(target)
    assert graph.systems[30_000_142].name == "Jita"
    assert target.read_bytes() == before


def test_shortest_paths_respect_security_policy(tiny_graph: UniverseGraph) -> None:
    highsec = SecurityPolicy(minimum_security=0.45)
    assert tiny_graph.shortest_path(1, 3, highsec) == (1, 2, 3)
    assert tiny_graph.shortest_path(1, 4, highsec) is None
    assert tiny_graph.distances_from(1, {1, 2, 3, 4}, highsec) == {1: 0, 2: 1, 3: 2}


def test_avoided_system_disconnects_route(tiny_graph: UniverseGraph) -> None:
    policy = SecurityPolicy(minimum_security=None, avoided_system_ids=frozenset({2}))
    assert tiny_graph.shortest_path(1, 3, policy) is None
    assert tiny_graph.jump_matrix([1, 3], policy) == {(1, 1): 0, (3, 3): 0}


def test_gate_threat_avoid_blocks_an_intermediate_transit_system(
    tiny_graph: UniverseGraph,
    now: datetime,
) -> None:
    policy = SecurityPolicy(
        minimum_security=None,
        threat_avoided_system_ids=frozenset({2}),
        threat_categories=frozenset({ThreatCategory.ANY_GATE_PVP}),
        threat_min_events=1,
        threat_intel_fetched_at=now,
        threat_window_seconds=7_200,
        threat_gate_radius_m=250_000,
    )
    # Systems 1 and 3 are themselves safe; system 2 is their only connecting gate transit.
    assert tiny_graph.shortest_path(1, 3, policy) is None
    assert tiny_graph.distances_from(1, {3}, policy) == {}


def test_reachable_system_ball_respects_jump_budget_and_security(
    tiny_graph: UniverseGraph,
) -> None:
    highsec = SecurityPolicy(minimum_security=0.45)
    assert tiny_graph.reachable_system_ids(1, highsec, max_jumps=0) == frozenset({1})
    assert tiny_graph.reachable_system_ids(1, highsec, max_jumps=1) == frozenset({1, 2})
    assert tiny_graph.reachable_system_ids(1, highsec, max_jumps=2) == frozenset({1, 2, 3})

    unrestricted = SecurityPolicy(minimum_security=None)
    assert tiny_graph.reachable_system_ids(1, unrestricted, max_jumps=2) == frozenset({1, 2, 3, 4})
    with pytest.raises(ValueError, match="max_jumps cannot be negative"):
        tiny_graph.reachable_system_ids(1, highsec, max_jumps=-1)


def test_region_security_scopes_are_conservative_for_mixed_regions(
    tiny_graph: UniverseGraph,
) -> None:
    assert tiny_graph.region_ids_for_security_bands({SecurityBand.HIGH}) == frozenset({10})
    assert tiny_graph.region_ids_for_security_bands({SecurityBand.LOW}) == frozenset({10})
    assert tiny_graph.region_ids_for_security_bands({SecurityBand.NULL}) == frozenset()
    with pytest.raises(ValueError, match="at least one security band"):
        tiny_graph.region_ids_for_security_bands(set())


def test_jump_matrix_cache_returns_a_defensive_copy(tiny_graph: UniverseGraph) -> None:
    policy = SecurityPolicy(minimum_security=0.45)
    first = tiny_graph.jump_matrix([1, 2, 3], policy)
    first[(1, 3)] = 999
    second = tiny_graph.jump_matrix([3, 2, 1], policy)
    assert second[(1, 3)] == 2


def test_bundled_sde_is_current_and_contains_jita() -> None:
    graph = load_bundled_graph()
    assert graph.metadata.build_number == 3_494_416
    assert graph.systems[30_000_142].name == "Jita"
    assert graph.station_system(60_003_760) == 30_000_142
    assert len(graph.systems) > 8_000
    assert len(graph.gates) == 13_978
    assert graph.type_groups[72].name == "Smart Bomb"
    assert len(graph.type_group_by_type_id) > 50_000
    assert graph.regions[10000002].faction_id == 500001
    assert 10000002 in graph.empire_region_ids()  # The Forge
    assert 10000003 not in graph.empire_region_ids()  # player-sovereign nullsec
    assert 19000001 not in graph.empire_region_ids()  # special highsec without SDE faction


def test_missing_sde_database_is_rejected(tmp_path: Path) -> None:
    missing = tmp_path / "missing.sqlite3"
    try:
        UniverseGraph.from_sqlite(missing)
    except FileNotFoundError as error:
        assert "not found" in str(error)
    else:  # pragma: no cover - defensive assertion
        raise AssertionError("expected FileNotFoundError")


def test_graph_owns_topology_and_survives_worker_serialization(tiny_graph: UniverseGraph) -> None:
    import pickle
    from operator import setitem

    systems = dict(tiny_graph.systems)
    adjacency = dict(tiny_graph.adjacency)
    graph = UniverseGraph(
        systems=systems,
        adjacency=adjacency,
        station_systems=tiny_graph.station_systems,
        regions=tiny_graph.regions,
        metadata=tiny_graph.metadata,
    )
    policy = SecurityPolicy()
    assert graph.shortest_path(1, 3, policy) == (1, 2, 3)
    adjacency[2] = ()
    systems.clear()
    assert graph.distances_from(3, {1}, policy) == {1: 2}
    with pytest.raises(TypeError):
        setitem(graph.adjacency, 2, ())  # type: ignore[call-overload]
    restored = pickle.loads(pickle.dumps(graph))
    assert restored.jump_matrix([1, 2, 3], policy) == graph.jump_matrix([1, 2, 3], policy)


def test_direction_and_unknown_endpoints_are_preserved(tiny_graph: UniverseGraph) -> None:
    graph = UniverseGraph(
        systems=tiny_graph.systems,
        adjacency={1: (2,), 2: (3,)},
        station_systems=tiny_graph.station_systems,
        regions=tiny_graph.regions,
        metadata=tiny_graph.metadata,
    )
    policy = SecurityPolicy()
    assert graph.shortest_path(1, 3, policy) == (1, 2, 3)
    assert graph.shortest_path(3, 1, policy) is None
    assert graph.shortest_path(999, 999, policy) is None
    assert graph.distances_from(999, {1, 999}, policy) == {}
    assert graph.reachable_system_ids(3, policy, max_jumps=10) == frozenset({3})


def test_distances_match_python_across_policies_and_worker_restart(
    tiny_graph: UniverseGraph,
) -> None:
    import pickle

    graph = UniverseGraph(
        systems=tiny_graph.systems,
        adjacency={1: (2,), 2: (3, 4), 4: (1,)},
        regions=tiny_graph.regions,
        station_systems={},
        metadata=tiny_graph.metadata,
    )
    policies = [
        SecurityPolicy(minimum_security=None, avoided_system_ids=frozenset({i}))
        for i in range(1, 11)
    ]
    policies += [policies[1], SecurityPolicy(minimum_security=0.45)]

    def results(g: UniverseGraph) -> list[dict[int, int]]:
        return [
            g.distances_from(source, {1, 2, 3, 4, 99}, policy)
            for policy in policies
            for source in (1, 3, 4, 99)
        ]

    actual = results(graph)
    assert actual[-4] == {1: 0, 2: 1, 3: 2}
    assert actual[-3] == {3: 0}
    assert actual[-8] == {1: 0}
    assert results(pickle.loads(pickle.dumps(graph))) == actual
    for policy in policies:
        for source in (1, 3, 4, 99):
            expected = {source: 0} if graph.system_allowed(source, policy) else {}
            for here in range(len(graph.systems)):
                for node, distance in tuple(expected.items()):
                    if distance != here:
                        continue
                    for neighbor in graph.adjacency[node]:
                        if graph.system_allowed(neighbor, policy):
                            expected.setdefault(neighbor, distance + 1)
            assert graph.distances_from(source, set(graph.systems), policy) == expected
            for radius in range(4):
                assert graph.reachable_system_ids(source, policy, max_jumps=radius) == {
                    v for v, d in expected.items() if d <= radius
                }
            for target, d in expected.items():
                route = graph.shortest_path(source, target, policy)
                assert route and len(route) == d + 1 and route[0] == source and route[-1] == target
