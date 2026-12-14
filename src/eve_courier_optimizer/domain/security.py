"""Gate observations, security bands and the policy that admits or rejects systems."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class SecurityBand(StrEnum):
    """Displayed EVE security bands derived from the SDE's raw security status."""

    HIGH = "high"
    LOW = "low"
    NULL = "null"


class ThreatCategory(StrEnum):
    """Gate-to-gate danger signatures available from enriched zKill killmails."""

    SUICIDE_GANK = "suicide_gank"
    SMARTBOMB = "smartbomb"
    HEAVY_INTERDICTOR = "heavy_interdictor"
    CARRIER = "carrier"
    GATE_CAMP = "gate_camp"
    HAULER_LOSS = "hauler_loss"
    ANY_GATE_PVP = "any_gate_pvp"


class GateEvidence(StrEnum):
    """Why a killmail is considered relevant to stargate travel."""

    ZKILL_LOCATION = "zkill_location"
    VICTIM_POSITION = "victim_position"


def security_band(security_status: float) -> SecurityBand:
    """Classify raw SDE security using the route model's 0.45 high-sec boundary."""

    if security_status >= 0.45:
        return SecurityBand.HIGH
    if security_status > 0.0:
        return SecurityBand.LOW
    return SecurityBand.NULL


@dataclass(frozen=True, slots=True)
class SystemKillActivity:
    """One ESI system-kill activity row; this is not a suicide-gank classification."""

    system_id: int
    ship_kills: int
    pod_kills: int
    npc_kills: int

    def __post_init__(self) -> None:
        if self.system_id <= 0:
            raise ValueError("activity system_id must be positive")
        if self.ship_kills < 0 or self.pod_kills < 0 or self.npc_kills < 0:
            raise ValueError("system kill counts cannot be negative")


@dataclass(frozen=True, slots=True)
class GateThreatEvent:
    """One player-caused kill located at, or close to, an SDE stargate.

    Pure NPC losses are never materialized as events. ``categories`` records observed signatures,
    not a claim that every future gate transit will encounter the same attackers.
    """

    killmail_id: int
    occurred_at: datetime
    system_id: int
    region_id: int
    gate_id: int
    distance_to_gate_m: int
    evidence: GateEvidence
    categories: frozenset[ThreatCategory]
    victim_ship_type_id: int
    attacker_ship_type_ids: tuple[int, ...] = ()
    attacker_weapon_type_ids: tuple[int, ...] = ()
    player_attacker_count: int = 0
    zkill_labels: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            min(
                self.killmail_id,
                self.system_id,
                self.region_id,
                self.gate_id,
                self.victim_ship_type_id,
            )
            <= 0
        ):
            raise ValueError("gate-threat identifiers must be positive")
        if self.occurred_at.tzinfo is None:
            raise ValueError("gate-threat timestamp must be timezone-aware")
        if self.distance_to_gate_m < 0 or not math.isfinite(float(self.distance_to_gate_m)):
            raise ValueError("gate-threat distance must be finite and non-negative")
        if not self.categories:
            raise ValueError("gate-threat event needs at least one category")
        if self.player_attacker_count <= 0:
            raise ValueError("gate-threat event needs at least one player attacker")
        if any(type_id <= 0 for type_id in self.attacker_ship_type_ids):
            raise ValueError("attacker ship type IDs must be positive")
        if any(type_id <= 0 for type_id in self.attacker_weapon_type_ids):
            raise ValueError("attacker weapon type IDs must be positive")


@dataclass(frozen=True, slots=True)
class SecurityPolicy:
    """Declared system constraints for stargate routing.

    CCP's documented route model treats security status >= 0.45 as high-security.
    ``allowed_bands`` supersedes the legacy ``minimum_security`` threshold when supplied. The
    separate manual/activity avoidance sets make the proof's policy boundary auditable.
    """

    minimum_security: float | None = 0.45
    avoided_system_ids: frozenset[int] = field(default_factory=frozenset[int])
    allowed_bands: frozenset[SecurityBand] | None = None
    gank_avoided_system_ids: frozenset[int] = field(default_factory=frozenset[int])
    gank_ship_kill_threshold: int | None = None
    gank_activity_fetched_at: datetime | None = None
    threat_avoided_system_ids: frozenset[int] = field(default_factory=frozenset[int])
    threat_categories: frozenset[ThreatCategory] = field(default_factory=frozenset[ThreatCategory])
    threat_min_events: int | None = None
    threat_intel_fetched_at: datetime | None = None
    threat_window_seconds: int | None = None
    threat_gate_radius_m: int | None = None
    threat_coverage_region_ids: frozenset[int] = field(default_factory=frozenset[int])
    threat_incomplete_region_ids: frozenset[int] = field(default_factory=frozenset[int])

    def __post_init__(self) -> None:
        if self.minimum_security is not None and not math.isfinite(self.minimum_security):
            raise ValueError("minimum security must be finite")
        if self.allowed_bands is not None and not self.allowed_bands:
            raise ValueError("at least one security band must be allowed")
        if self.gank_ship_kill_threshold is not None and self.gank_ship_kill_threshold <= 0:
            raise ValueError("gank ship-kill threshold must be positive")
        if (
            self.gank_activity_fetched_at is not None
            and self.gank_activity_fetched_at.tzinfo is None
        ):
            raise ValueError("gank activity timestamp must be timezone-aware")
        if self.gank_avoided_system_ids and self.gank_ship_kill_threshold is None:
            raise ValueError("gank-derived avoids require a ship-kill threshold")
        if self.gank_ship_kill_threshold is not None and self.gank_activity_fetched_at is None:
            raise ValueError("gank awareness requires a recorded activity timestamp")
        if self.threat_min_events is not None and self.threat_min_events <= 0:
            raise ValueError("gate-threat minimum event count must be positive")
        if self.threat_window_seconds is not None and self.threat_window_seconds <= 0:
            raise ValueError("gate-threat window must be positive")
        if self.threat_gate_radius_m is not None and self.threat_gate_radius_m < 0:
            raise ValueError("gate-threat radius cannot be negative")
        if self.threat_intel_fetched_at is not None and self.threat_intel_fetched_at.tzinfo is None:
            raise ValueError("gate-threat timestamp must be timezone-aware")
        threat_enabled = bool(self.threat_categories) or bool(self.threat_avoided_system_ids)
        if threat_enabled and self.threat_min_events is None:
            raise ValueError("gate-threat categories require a minimum event count")
        if threat_enabled and self.threat_intel_fetched_at is None:
            raise ValueError("gate-threat categories require a recorded intel timestamp")
        if threat_enabled and self.threat_window_seconds is None:
            raise ValueError("gate-threat categories require a recorded lookback window")
        if threat_enabled and self.threat_gate_radius_m is None:
            raise ValueError("gate-threat categories require a recorded gate radius")
        if self.threat_avoided_system_ids and not self.threat_categories:
            raise ValueError("gate-threat avoids require at least one selected category")
        if any(region_id <= 0 for region_id in self.threat_coverage_region_ids):
            raise ValueError("gate-threat coverage region IDs must be positive")
        if any(region_id <= 0 for region_id in self.threat_incomplete_region_ids):
            raise ValueError("gate-threat incomplete region IDs must be positive")

    def rejection_reason(self, system_id: int, security_status: float) -> str | None:
        """Return the first declared policy that excludes a system, if any."""

        if system_id in self.avoided_system_ids:
            return "manual_avoid_policy"
        if system_id in self.threat_avoided_system_ids:
            return "gate_threat_policy"
        if system_id in self.gank_avoided_system_ids:
            return "gank_activity_policy"
        if self.allowed_bands is not None:
            return (
                None if security_band(security_status) in self.allowed_bands else "security_policy"
            )
        if self.minimum_security is not None and security_status < self.minimum_security:
            return "security_policy"
        return None

    def permits(self, system_id: int, security_status: float) -> bool:
        return self.rejection_reason(system_id, security_status) is None
