"""Public listings, frozen observations, resolved stations and accepted shipments."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .security import GateThreatEvent, SystemKillActivity


def parse_esi_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("ESI timestamp must include a timezone")
    return parsed.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class PublicCourierContract:
    contract_id: int
    origin_location_id: int
    destination_location_id: int
    volume_units: int
    collateral_units: int
    reward_units: int
    date_expired: datetime
    days_to_complete: int
    title: str = ""
    date_issued: datetime | None = None

    def __post_init__(self) -> None:
        if self.contract_id <= 0:
            raise ValueError("contract_id must be positive")
        if self.origin_location_id <= 0 or self.destination_location_id <= 0:
            raise ValueError("contract locations must be positive")
        if self.volume_units < 0 or self.collateral_units < 0 or self.reward_units < 0:
            raise ValueError("volume, collateral and reward cannot be negative")
        if self.days_to_complete <= 0:
            raise ValueError("days_to_complete must be positive")
        if self.date_expired.tzinfo is None:
            raise ValueError("date_expired must be timezone-aware")

    @property
    def delivery_window_seconds(self) -> int:
        return self.days_to_complete * 86_400

    def last_pickup_second(self, departure: datetime) -> int:
        """Last integral arrival strictly before listing expiry, including fractional seconds."""
        return (self.date_expired - departure - timedelta(microseconds=1)) // timedelta(seconds=1)


@dataclass(frozen=True, slots=True)
class ContractSnapshot:
    fetched_at: datetime
    compatibility_date: str
    sde_build_number: int
    region_ids: tuple[int, ...]
    contracts: tuple[PublicCourierContract, ...]
    system_kills_fetched_at: datetime | None = None
    system_kill_activity: tuple[SystemKillActivity, ...] = ()
    threat_intel_fetched_at: datetime | None = None
    threat_window_seconds: int | None = None
    threat_gate_radius_m: int | None = None
    threat_coverage_region_ids: tuple[int, ...] = ()
    threat_incomplete_region_ids: tuple[int, ...] = ()
    threat_killmails_seen: int = 0
    gate_threat_events: tuple[GateThreatEvent, ...] = ()

    def __post_init__(self) -> None:
        if self.fetched_at.tzinfo is None:
            raise ValueError("snapshot time must be timezone-aware")
        if self.system_kills_fetched_at is not None and self.system_kills_fetched_at.tzinfo is None:
            raise ValueError("system-kill activity time must be timezone-aware")
        if self.system_kill_activity and self.system_kills_fetched_at is None:
            raise ValueError("system-kill activity requires its fetched-at timestamp")
        if self.threat_intel_fetched_at is not None and self.threat_intel_fetched_at.tzinfo is None:
            raise ValueError("threat-intel time must be timezone-aware")
        if self.threat_killmails_seen < 0:
            raise ValueError("threat killmail count cannot be negative")
        if self.threat_window_seconds is not None and self.threat_window_seconds <= 0:
            raise ValueError("threat-intel window must be positive")
        if self.threat_gate_radius_m is not None and self.threat_gate_radius_m < 0:
            raise ValueError("threat-intel gate radius cannot be negative")
        threat_payload_present = bool(
            self.gate_threat_events
            or self.threat_coverage_region_ids
            or self.threat_incomplete_region_ids
            or self.threat_killmails_seen
        )
        if threat_payload_present and self.threat_intel_fetched_at is None:
            raise ValueError("threat-intel payload requires its fetched-at timestamp")
        if self.threat_intel_fetched_at is not None and (
            self.threat_window_seconds is None or self.threat_gate_radius_m is None
        ):
            raise ValueError("threat-intel timestamp requires window and gate radius")
        contract_ids = [contract.contract_id for contract in self.contracts]
        if len(contract_ids) != len(set(contract_ids)):
            raise ValueError("snapshot contract IDs must be unique")
        activity_system_ids = [item.system_id for item in self.system_kill_activity]
        if len(activity_system_ids) != len(set(activity_system_ids)):
            raise ValueError("system-kill activity IDs must be unique")
        killmail_ids = [item.killmail_id for item in self.gate_threat_events]
        if len(killmail_ids) != len(set(killmail_ids)):
            raise ValueError("gate-threat killmail IDs must be unique")
        for label, region_values in (
            ("coverage", self.threat_coverage_region_ids),
            ("incomplete", self.threat_incomplete_region_ids),
        ):
            if any(region_id <= 0 for region_id in region_values):
                raise ValueError(f"threat {label} region IDs must be positive")
            if len(region_values) != len(set(region_values)):
                raise ValueError(f"threat {label} region IDs must be unique")


@dataclass(frozen=True, slots=True, kw_only=True)
class RoutableContract(PublicCourierContract):
    """A public courier whose NPC station endpoints have been resolved in the SDE."""

    origin_system_id: int
    destination_system_id: int

    def __post_init__(self) -> None:
        PublicCourierContract.__post_init__(self)
        if self.origin_system_id <= 0 or self.destination_system_id <= 0:
            raise ValueError("system IDs must be positive")

    @classmethod
    def resolve(
        cls,
        contract: PublicCourierContract,
        origin_system_id: int,
        destination_system_id: int,
    ) -> RoutableContract:
        return cls(
            contract_id=contract.contract_id,
            origin_location_id=contract.origin_location_id,
            destination_location_id=contract.destination_location_id,
            volume_units=contract.volume_units,
            collateral_units=contract.collateral_units,
            reward_units=contract.reward_units,
            date_expired=contract.date_expired,
            days_to_complete=contract.days_to_complete,
            title=contract.title,
            date_issued=contract.date_issued,
            origin_system_id=origin_system_id,
            destination_system_id=destination_system_id,
        )


@dataclass(frozen=True, slots=True)
class ActiveShipment:
    """An already accepted courier contract during replanning.

    ``picked`` distinguishes collateral-only commitments awaiting pickup from packages already in
    cargo. Both are mandatory: replanning may reorder them but may not silently drop them.
    """

    contract: RoutableContract
    deadline: datetime
    picked: bool = True

    def __post_init__(self) -> None:
        if self.deadline.tzinfo is None:
            raise ValueError("active-shipment deadline must be timezone-aware")

    @classmethod
    def accepted(cls, contract: RoutableContract, at: datetime, *, picked: bool) -> ActiveShipment:
        """Fix the delivery deadline once, at acceptance, even for later pickups."""
        return cls(contract, at + timedelta(days=contract.days_to_complete), picked)

    @property
    def pending_system_ids(self) -> tuple[int, ...]:
        """Only uncollected cargo still requires a visit to its origin."""
        if self.picked:
            return (self.contract.destination_system_id,)
        return self.contract.origin_system_id, self.contract.destination_system_id

    def last_delivery_second(self, departure: datetime) -> int:
        """Delivery completion is inclusive; a deadline before departure stays negative."""
        return (self.deadline - departure) // timedelta(seconds=1)


@dataclass(frozen=True, slots=True)
class ShipmentLoad:
    """Every acceptance locks funds. Only collected parcels occupy the hold."""

    contract_ids: frozenset[int]
    cargo_units: int
    collateral_units: int
    parcel_count: int
    reward_units: int

    @classmethod
    def from_shipments(cls, shipments: tuple[ActiveShipment, ...]) -> ShipmentLoad:
        ids = frozenset(s.contract.contract_id for s in shipments)
        if len(ids) != len(shipments):
            raise ValueError("active shipment contract IDs must be unique")
        return cls(
            contract_ids=ids,
            cargo_units=sum(s.contract.volume_units for s in shipments if s.picked),
            collateral_units=sum(s.contract.collateral_units for s in shipments),
            parcel_count=sum(s.picked for s in shipments),
            reward_units=sum(s.contract.reward_units for s in shipments),
        )

    def check_limits(
        self,
        *,
        cargo_capacity_units: int,
        collateral_budget_units: int,
        max_simultaneous_contracts: int | None,
    ) -> None:
        if self.cargo_units > cargo_capacity_units:
            raise ValueError("active shipments exceed cargo capacity")
        if self.collateral_units > collateral_budget_units:
            raise ValueError("active shipments exceed collateral budget")
        if (
            max_simultaneous_contracts is not None
            and self.parcel_count > max_simultaneous_contracts
        ):
            raise ValueError("active shipments exceed the simultaneous-contract limit")
