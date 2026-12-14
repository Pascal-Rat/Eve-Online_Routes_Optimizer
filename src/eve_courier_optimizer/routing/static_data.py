"""Read the route subset of CCP's Static Data Export from a read-only database."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict


@dataclass(frozen=True, slots=True)
class SolarSystem:
    system_id: int
    region_id: int
    name: str
    security_status: float


@dataclass(frozen=True, slots=True)
class Region:
    region_id: int
    name: str
    faction_id: int | None = None


@dataclass(frozen=True, slots=True)
class Stargate:
    gate_id: int
    system_id: int
    x_m: float
    y_m: float
    z_m: float


@dataclass(frozen=True, slots=True)
class TypeGroup:
    group_id: int
    category_id: int
    name: str


@dataclass(frozen=True, slots=True)
class SdeMetadata:
    build_number: int
    release_date: str
    source_url: str


class UniverseData(TypedDict):
    systems: dict[int, SolarSystem]
    adjacency: dict[int, tuple[int, ...]]
    station_systems: dict[int, int]
    regions: dict[int, Region]
    metadata: SdeMetadata
    gates: dict[int, Stargate]
    type_groups: dict[int, TypeGroup]
    type_group_by_type_id: dict[int, int]


def read_sde(path: Path) -> UniverseData:
    if not path.exists():
        raise FileNotFoundError(f"SDE route database not found: {path}")
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        system_rows = connection.execute(
            "SELECT system_id, region_id, name, security_status FROM systems"
        ).fetchall()
        jump_rows = connection.execute("SELECT from_system_id, to_system_id FROM jumps").fetchall()
        station_rows = connection.execute("SELECT station_id, system_id FROM stations").fetchall()
        region_columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(regions)").fetchall()
        }
        region_rows = connection.execute(
            "SELECT region_id, name, faction_id FROM regions"
            if "faction_id" in region_columns
            else "SELECT region_id, name, NULL FROM regions"
        ).fetchall()
        table_names = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        gate_rows = (
            connection.execute("SELECT gate_id, system_id, x_m, y_m, z_m FROM gates").fetchall()
            if "gates" in table_names
            else []
        )
        group_rows = (
            connection.execute("SELECT group_id, category_id, name FROM type_groups").fetchall()
            if "type_groups" in table_names
            else []
        )
        type_rows = (
            connection.execute("SELECT type_id, group_id FROM item_types").fetchall()
            if "item_types" in table_names
            else []
        )
        meta = dict(connection.execute("SELECT key, value FROM metadata").fetchall())

    systems = {
        int(row[0]): SolarSystem(int(row[0]), int(row[1]), str(row[2]), float(row[3]))
        for row in system_rows
    }
    adjacency_work: dict[int, list[int]] = {system_id: [] for system_id in systems}
    for from_id, to_id in jump_rows:
        adjacency_work.setdefault(int(from_id), []).append(int(to_id))
    adjacency = {system_id: tuple(neighbours) for system_id, neighbours in adjacency_work.items()}
    stations = {int(row[0]): int(row[1]) for row in station_rows}
    regions = {
        int(row[0]): Region(
            int(row[0]),
            str(row[1]),
            int(row[2]) if row[2] is not None else None,
        )
        for row in region_rows
    }
    gates = {
        int(row[0]): Stargate(
            int(row[0]),
            int(row[1]),
            float(row[2]),
            float(row[3]),
            float(row[4]),
        )
        for row in gate_rows
    }
    type_groups = {
        int(row[0]): TypeGroup(int(row[0]), int(row[1]), str(row[2])) for row in group_rows
    }
    type_group_by_type_id = {int(row[0]): int(row[1]) for row in type_rows}
    metadata = SdeMetadata(
        build_number=int(meta["build_number"]),
        release_date=meta["release_date"],
        source_url=meta["source_url"],
    )
    return UniverseData(
        systems=systems,
        adjacency=adjacency,
        station_systems=stations,
        regions=regions,
        metadata=metadata,
        gates=gates,
        type_groups=type_groups,
        type_group_by_type_id=type_group_by_type_id,
    )
