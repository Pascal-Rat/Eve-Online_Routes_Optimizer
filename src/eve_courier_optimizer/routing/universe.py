"""Find permitted gate paths and resolve names and locations in the EVE universe."""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from importlib.resources import as_file, files
from pathlib import Path
from types import MappingProxyType
from typing import Final

from eve_courier_optimizer import backend
from eve_courier_optimizer.domain import SecurityBand, SecurityPolicy, security_band

from .static_data import Region as Region
from .static_data import SdeMetadata as SdeMetadata
from .static_data import SolarSystem as SolarSystem
from .static_data import Stargate as Stargate
from .static_data import TypeGroup as TypeGroup
from .static_data import read_sde

DEFAULT_SDE_RESOURCE: Final = "data/route_sde.sqlite3"


type PolicyKey = tuple[float | None, frozenset[SecurityBand] | None, frozenset[int]]


def _policy_key(policy: SecurityPolicy) -> PolicyKey:
    return (
        policy.minimum_security if policy.allowed_bands is None else None,
        policy.allowed_bands,
        policy.avoided_system_ids
        | policy.gank_avoided_system_ids
        | policy.threat_avoided_system_ids,
    )


@dataclass(slots=True)
class _ShortestPaths:
    distances: dict[int, int]
    parents: dict[int, int]

    def path_to(self, source: int, destination: int) -> tuple[int, ...] | None:
        if destination not in self.distances:
            return None
        path = [destination]
        while path[-1] != source:
            path.append(self.parents[path[-1]])
        return tuple(reversed(path))


def _shortest_paths(
    adjacency: dict[int, tuple[int, ...]],
    source: int,
    *,
    targets: set[int] | None = None,
    max_jumps: int | None = None,
) -> _ShortestPaths:
    if source not in adjacency:
        return _ShortestPaths({}, {})
    distances = {source: 0}
    parents: dict[int, int] = {}
    remaining = targets - {source} if targets is not None else None
    queue = deque([source])
    while queue and (remaining is None or remaining):
        node = queue.popleft()
        distance = distances[node]
        if max_jumps is not None and distance >= max_jumps:
            continue
        for neighbor in adjacency[node]:
            if neighbor not in distances:
                distances[neighbor] = distance + 1
                parents[neighbor] = node
                # Every gate costs one jump, so first discovery fixes the shortest path.
                if remaining is not None:
                    remaining.discard(neighbor)
                    if not remaining:
                        return _ShortestPaths(distances, parents)
                queue.append(neighbor)
    return _ShortestPaths(distances, parents)


class UniverseGraph:
    """In-memory static stargate graph optimized for many route queries."""

    def __init__(
        self,
        *,
        systems: Mapping[int, SolarSystem],
        adjacency: Mapping[int, tuple[int, ...]],
        station_systems: Mapping[int, int],
        regions: Mapping[int, Region],
        metadata: SdeMetadata,
        gates: Mapping[int, Stargate] | None = None,
        type_groups: Mapping[int, TypeGroup] | None = None,
        type_group_by_type_id: Mapping[int, int] | None = None,
    ) -> None:
        self._systems = dict(systems)
        self._adjacency = {node: tuple(sorted(set(adjacency.get(node, ())))) for node in systems}
        self._station_systems = dict(station_systems)
        self._regions = dict(regions)
        self.metadata = metadata
        self._gates = dict(gates or {})
        self._type_groups = dict(type_groups or {})
        self._type_group_by_type_id = dict(type_group_by_type_id or {})
        region_bands: dict[int, set[SecurityBand]] = {
            region_id: set() for region_id in self._regions
        }
        for system in self._systems.values():
            region_bands.setdefault(system.region_id, set()).add(
                security_band(system.security_status)
            )
        self._region_security_bands = {
            region_id: frozenset(bands) for region_id, bands in region_bands.items()
        }
        gates_by_system: dict[int, list[Stargate]] = {}
        for gate in self._gates.values():
            gates_by_system.setdefault(gate.system_id, []).append(gate)
        self._gates_by_system = {
            system_id: tuple(sorted(items, key=lambda item: item.gate_id))
            for system_id, items in gates_by_system.items()
        }
        self._reset_caches()

    def _reset_caches(self) -> None:
        self._native_gates: dict[PolicyKey, backend.Gates] = {}
        self._policy_graphs: OrderedDict[PolicyKey, dict[int, tuple[int, ...]]] = OrderedDict()
        self._matrix_cache: OrderedDict[
            tuple[PolicyKey, tuple[int, ...]], dict[tuple[int, int], int]
        ] = OrderedDict()
        self._path_cache: OrderedDict[tuple[int, int, PolicyKey], tuple[int, ...] | None] = (
            OrderedDict()
        )

    def __getstate__(self) -> dict[str, object]:
        # Spawned workers need the SDE, not the parent's expendable query caches.
        return {
            key: value
            for key, value in self.__dict__.items()
            if key not in {"_native_gates", "_policy_graphs", "_matrix_cache", "_path_cache"}
        }

    def __setstate__(self, state: dict[str, object]) -> None:
        self.__dict__.update(state)
        self._reset_caches()

    @property
    def systems(self) -> Mapping[int, SolarSystem]:
        return MappingProxyType(self._systems)

    @property
    def adjacency(self) -> Mapping[int, tuple[int, ...]]:
        return MappingProxyType(self._adjacency)

    @property
    def station_systems(self) -> Mapping[int, int]:
        return MappingProxyType(self._station_systems)

    @property
    def regions(self) -> Mapping[int, Region]:
        return MappingProxyType(self._regions)

    @property
    def gates(self) -> Mapping[int, Stargate]:
        return MappingProxyType(self._gates)

    @property
    def type_groups(self) -> Mapping[int, TypeGroup]:
        return MappingProxyType(self._type_groups)

    @property
    def type_group_by_type_id(self) -> Mapping[int, int]:
        return MappingProxyType(self._type_group_by_type_id)

    @classmethod
    def from_sqlite(cls, path: Path) -> UniverseGraph:
        return cls(**read_sde(path))

    def resolve_system(self, value: object) -> int:
        text = str(value).strip()
        if not text:
            raise ValueError("start system is required")
        try:
            system_id = int(text)
        except ValueError:
            matches = [
                system.system_id
                for system in self.systems.values()
                if system.name.casefold() == text.casefold()
            ]
            if len(matches) != 1:
                raise ValueError(f"could not resolve unique system {text!r}") from None
            return matches[0]
        if system_id not in self.systems:
            raise ValueError(f"unknown system ID {system_id}")
        return system_id

    def resolve_region(self, value: object) -> int:
        text = str(value).strip()
        if not text:
            raise ValueError("region cannot be empty")
        try:
            region_id = int(text)
        except ValueError:
            matches = [
                region.region_id
                for region in self.regions.values()
                if region.name.casefold() == text.casefold()
            ]
            if len(matches) != 1:
                raise ValueError(f"could not resolve unique region {text!r}") from None
            return matches[0]
        if region_id not in self.regions:
            raise ValueError(f"unknown region ID {region_id}")
        return region_id

    def station_system(self, location_id: int) -> int | None:
        return self._station_systems.get(location_id)

    def item_group(self, type_id: int) -> TypeGroup | None:
        """Return the SDE group for an item/ship/weapon type, when published in the SDE."""

        group_id = self._type_group_by_type_id.get(type_id)
        return self._type_groups.get(group_id) if group_id is not None else None

    def region_ids_for_security_bands(
        self,
        allowed_bands: Iterable[SecurityBand],
    ) -> frozenset[int]:
        """Return regions containing at least one system in an allowed security band.

        Region-level contract discovery is coarser than system-level route policy. Retaining a
        mixed-security region whenever *any* system matches makes this a safe acquisition filter;
        endpoint and transit systems are still checked individually by the planner.
        """

        bands = frozenset(allowed_bands)
        if not bands:
            raise ValueError("at least one security band is required")
        return frozenset(
            region_id
            for region_id, present_bands in self._region_security_bands.items()
            if bands & present_bands
        )

    def empire_region_ids(self) -> frozenset[int]:
        """Return SDE faction-owned high/low regions (NPC Empire space).

        ``factionID`` prevents special non-faction high-security regions from being mistaken for
        Empire space. Requiring a high- or low-security system deliberately excludes NPC nullsec;
        this preset means Empire space, not every region with NPC sovereignty.
        """

        empire_bands = frozenset({SecurityBand.HIGH, SecurityBand.LOW})
        return frozenset(
            region_id
            for region_id, region in self._regions.items()
            if region.faction_id is not None
            and bool(self._region_security_bands.get(region_id, frozenset()) & empire_bands)
        )

    def nearest_gate(
        self,
        system_id: int,
        position: tuple[float, float, float],
        *,
        maximum_distance_m: float,
    ) -> tuple[Stargate, float] | None:
        """Return the nearest gate inside a strict, caller-declared distance radius."""

        if maximum_distance_m < 0:
            raise ValueError("maximum gate distance cannot be negative")
        x_m, y_m, z_m = position
        nearest: tuple[Stargate, float] | None = None
        maximum_squared = maximum_distance_m * maximum_distance_m
        for gate in self._gates_by_system.get(system_id, ()):
            distance_squared = (gate.x_m - x_m) ** 2 + (gate.y_m - y_m) ** 2 + (gate.z_m - z_m) ** 2
            if distance_squared > maximum_squared:
                continue
            distance = distance_squared**0.5
            if nearest is None or distance < nearest[1]:
                nearest = (gate, distance)
        return nearest

    def system_allowed(self, system_id: int, policy: SecurityPolicy) -> bool:
        system = self._systems.get(system_id)
        return system is not None and policy.permits(system_id, system.security_status)

    def _permitted_graph(self, policy: SecurityPolicy) -> dict[int, tuple[int, ...]]:
        key = _policy_key(policy)
        cached = self._policy_graphs.get(key)
        if cached is not None:
            self._policy_graphs.move_to_end(key)
            return cached
        allowed = {
            node
            for node, system in self._systems.items()
            if policy.permits(node, system.security_status)
        }
        adjacency = {
            node: tuple(neighbor for neighbor in self._adjacency[node] if neighbor in allowed)
            for node in allowed
        }
        self._policy_graphs[key] = adjacency
        if len(self._policy_graphs) > 8:
            evicted, _ = self._policy_graphs.popitem(last=False)
            self._native_gates.pop(evicted, None)
        return adjacency

    def distances_from(
        self,
        source: int,
        targets: Iterable[int],
        policy: SecurityPolicy,
    ) -> dict[int, int]:
        targets = set(targets)
        if not targets:
            return {}
        graph = self._permitted_graph(policy)
        if backend.engine is not None:
            key = _policy_key(policy)
            try:
                if key not in self._native_gates:
                    self._native_gates[key] = backend.engine.Gates(graph)
                return self._native_gates[key].distances(source, list(targets))
            except (TypeError, OverflowError):
                pass  # Arbitrary Python IDs may exceed the native integer range.
        paths = _shortest_paths(graph, source, targets=targets)
        return {node: paths.distances[node] for node in targets if node in paths.distances}

    def reachable_system_ids(
        self,
        source: int,
        policy: SecurityPolicy,
        *,
        max_jumps: int,
    ) -> frozenset[int]:
        """Exact policy-permitted BFS ball, including the source at zero jumps."""
        if max_jumps < 0:
            raise ValueError("max_jumps cannot be negative")
        return frozenset(
            _shortest_paths(self._permitted_graph(policy), source, max_jumps=max_jumps).distances
        )

    def reachable_region_ids(
        self,
        source: int,
        policy: SecurityPolicy,
        *,
        max_jumps: int,
    ) -> frozenset[int]:
        """Return SDE regions containing a system inside the permitted BFS ball."""

        return frozenset(
            self._systems[system_id].region_id
            for system_id in self.reachable_system_ids(
                source,
                policy,
                max_jumps=max_jumps,
            )
        )

    def shortest_path(
        self,
        source: int,
        destination: int,
        policy: SecurityPolicy,
    ) -> tuple[int, ...] | None:
        """Return one shortest gate path, or ``None`` when the destination is unreachable."""

        key = (source, destination, _policy_key(policy))
        if key in self._path_cache:
            self._path_cache.move_to_end(key)
            return self._path_cache[key]
        adjacency = self._permitted_graph(policy)
        path = (
            _shortest_paths(adjacency, source, targets={destination}).path_to(source, destination)
            if source in adjacency and destination in adjacency
            else None
        )
        self._path_cache[key] = path
        if len(self._path_cache) > 2_048:
            self._path_cache.popitem(last=False)
        return path

    def jump_matrix(
        self,
        system_ids: Iterable[int],
        policy: SecurityPolicy,
    ) -> dict[tuple[int, int], int]:
        """Return a cached exact metric closure for one relevant system set and policy."""

        unique = tuple(sorted(set(system_ids)))
        key = (_policy_key(policy), unique)
        cached = self._matrix_cache.pop(key, None)
        if cached is not None:
            self._matrix_cache[key] = cached
            return dict(cached)
        matrix: dict[tuple[int, int], int] = {}
        for source in unique:
            distances = self.distances_from(source, unique, policy)
            for destination, jumps in distances.items():
                matrix[(source, destination)] = jumps
        self._matrix_cache[key] = matrix
        while len(self._matrix_cache) > 8:
            self._matrix_cache.popitem(last=False)
        return dict(matrix)


def load_bundled_graph() -> UniverseGraph:
    resource = files("eve_courier_optimizer").joinpath(DEFAULT_SDE_RESOURCE)
    with as_file(resource) as path:
        return UniverseGraph.from_sqlite(Path(path))
