"""Classify one observed loss using the gate locations and item groups in the SDE."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any, Final, cast

from eve_courier_optimizer.domain import (
    GateEvidence,
    GateThreatEvent,
    ThreatCategory,
    parse_esi_datetime,
)
from eve_courier_optimizer.routing.universe import Stargate, UniverseGraph

DEFAULT_GATE_RADIUS_M: Final = 250_000
_SMARTBOMB_GROUP: Final = 72
_HEAVY_INTERDICTOR_GROUP: Final = 894
_CARRIER_GROUPS: Final = frozenset({547, 659, 5120})
_HAULER_GROUPS: Final = frozenset({28, 380, 513, 883, 902, 941, 1202})


def _positive_ids(values: Iterable[object]) -> tuple[int, ...]:
    result: set[int] = set()
    for value in values:
        try:
            parsed = int(cast(Any, value))
        except (TypeError, ValueError):
            continue
        if parsed > 0:
            result.add(parsed)
    return tuple(sorted(result))


def _gate_for_killmail(
    row: Mapping[str, Any],
    graph: UniverseGraph,
    *,
    system_id: int,
    maximum_distance_m: int,
) -> tuple[Stargate, float, GateEvidence] | None:
    zkb = row.get("zkb")
    if isinstance(zkb, Mapping):
        zkb = cast(Mapping[str, Any], zkb)
        try:
            location_id = int(zkb.get("locationID", 0))
        except (TypeError, ValueError):
            location_id = 0
        exact_gate = graph.gates.get(location_id)
        if exact_gate is not None and exact_gate.system_id == system_id:
            return exact_gate, 0.0, GateEvidence.ZKILL_LOCATION

    victim = row.get("victim")
    if not isinstance(victim, Mapping):
        return None
    position = cast(Mapping[str, object], victim).get("position")
    if not isinstance(position, Mapping):
        return None
    try:
        coordinates = (
            float(cast(Any, position["x"])),
            float(cast(Any, position["y"])),
            float(cast(Any, position["z"])),
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(value) for value in coordinates):
        return None
    nearest = graph.nearest_gate(
        system_id,
        coordinates,
        maximum_distance_m=float(maximum_distance_m),
    )
    if nearest is None:
        return None
    return nearest[0], nearest[1], GateEvidence.VICTIM_POSITION


def classify_gate_threat(
    row: Mapping[str, Any],
    graph: UniverseGraph,
    *,
    maximum_distance_m: int = DEFAULT_GATE_RADIUS_M,
) -> GateThreatEvent | None:
    """Classify one killmail, returning ``None`` unless it is player PvP near a gate."""

    try:
        killmail_id = int(row["killmail_id"])
        system_id = int(row["solar_system_id"])
        occurred_at = parse_esi_datetime(str(row["killmail_time"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    system = graph.systems.get(system_id)
    if system is None:
        return None
    zkb = row.get("zkb")
    if not isinstance(zkb, Mapping):
        return None
    zkb = cast(Mapping[str, object], zkb)
    if bool(zkb.get("npc", False)):
        # This excludes pure NPC losses, including CONCORD destroying a ganker. Such a loss may be
        # evidence used by zKill's own post-processing, but it is not itself danger to a courier.
        return None
    attackers_raw = row.get("attackers")
    if not isinstance(attackers_raw, list):
        return None
    player_attackers = [
        cast(Mapping[str, Any], attacker)
        for attacker in cast(list[object], attackers_raw)
        if isinstance(attacker, Mapping)
        and cast(Mapping[str, object], attacker).get("character_id") is not None
    ]
    if not player_attackers:
        return None
    gate_match = _gate_for_killmail(
        row,
        graph,
        system_id=system_id,
        maximum_distance_m=maximum_distance_m,
    )
    if gate_match is None:
        return None

    victim = row.get("victim")
    if not isinstance(victim, Mapping):
        return None
    try:
        victim_ship_type_id = int(cast(Any, victim["ship_type_id"]))
    except (KeyError, TypeError, ValueError):
        return None
    ship_type_ids = _positive_ids(attacker.get("ship_type_id") for attacker in player_attackers)
    weapon_type_ids = _positive_ids(attacker.get("weapon_type_id") for attacker in player_attackers)
    ship_groups = {
        group.group_id
        for type_id in ship_type_ids
        if (group := graph.item_group(type_id)) is not None
    }
    weapon_groups = {
        group.group_id
        for type_id in weapon_type_ids
        if (group := graph.item_group(type_id)) is not None
    }
    victim_group = graph.item_group(victim_ship_type_id)
    labels_raw = zkb.get("labels", [])
    labels = tuple(
        sorted({str(label) for label in cast(list[object], labels_raw)})
        if isinstance(labels_raw, list)
        else ()
    )

    categories = {ThreatCategory.ANY_GATE_PVP}
    if "ganked" in labels:
        categories.add(ThreatCategory.SUICIDE_GANK)
    if _SMARTBOMB_GROUP in weapon_groups:
        categories.add(ThreatCategory.SMARTBOMB)
    if _HEAVY_INTERDICTOR_GROUP in ship_groups:
        categories.add(ThreatCategory.HEAVY_INTERDICTOR)
    if ship_groups & _CARRIER_GROUPS:
        categories.add(ThreatCategory.CARRIER)
    if len(player_attackers) >= 2:
        categories.add(ThreatCategory.GATE_CAMP)
    if victim_group is not None and victim_group.group_id in _HAULER_GROUPS:
        categories.add(ThreatCategory.HAULER_LOSS)

    gate, distance, evidence = gate_match
    return GateThreatEvent(
        killmail_id=killmail_id,
        occurred_at=occurred_at,
        system_id=system_id,
        region_id=system.region_id,
        gate_id=gate.gate_id,
        distance_to_gate_m=int(round(distance)),
        evidence=evidence,
        categories=frozenset(categories),
        victim_ship_type_id=victim_ship_type_id,
        attacker_ship_type_ids=ship_type_ids,
        attacker_weapon_type_ids=weapon_type_ids,
        player_attacker_count=len(player_attackers),
        zkill_labels=labels,
    )
