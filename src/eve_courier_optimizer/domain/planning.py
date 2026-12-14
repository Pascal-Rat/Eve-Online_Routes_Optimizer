"""Trip limits and the scope of a planning run."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from .contracts import ActiveShipment
from .security import SecurityPolicy


class CollateralMode(StrEnum):
    """How optional public contracts consume collateral."""

    LOCKED = "locked"
    ROLLING = "rolling"


@dataclass(frozen=True, slots=True)
class TravelTimeModel:
    """Deterministic time model under which an optimality proof is meaningful."""

    seconds_per_jump: int = 60
    service_seconds: int = 30

    def __post_init__(self) -> None:
        if self.seconds_per_jump <= 0:
            raise ValueError("seconds_per_jump must be positive")
        if self.service_seconds < 0:
            raise ValueError("service_seconds cannot be negative")


@dataclass(frozen=True, slots=True)
class PlanningConstraints:
    start_system_id: int
    cargo_capacity_units: int
    collateral_budget_units: int
    horizon_seconds: int
    snapshot_time: datetime
    collateral_mode: CollateralMode = CollateralMode.LOCKED
    travel: TravelTimeModel = field(default_factory=TravelTimeModel)
    security: SecurityPolicy = field(default_factory=SecurityPolicy)
    return_to_start: bool = True
    required_system_ids: frozenset[int] = frozenset()
    finish_system_id: int | None = None
    max_simultaneous_contracts: int | None = None

    def __post_init__(self) -> None:
        if self.start_system_id <= 0:
            raise ValueError("start_system_id must be positive")
        if self.cargo_capacity_units < 0 or self.collateral_budget_units < 0:
            raise ValueError("capacity and collateral budget cannot be negative")
        if self.horizon_seconds < 0:
            raise ValueError("horizon cannot be negative")
        if self.snapshot_time.tzinfo is None:
            raise ValueError("snapshot_time must be timezone-aware")
        if any(system_id <= 0 for system_id in self.required_system_ids):
            raise ValueError("required route system IDs must be positive")
        if self.finish_system_id is not None and self.finish_system_id <= 0:
            raise ValueError("finish_system_id must be positive when supplied")
        if (
            self.return_to_start
            and self.finish_system_id is not None
            and self.finish_system_id != self.start_system_id
        ):
            raise ValueError("a loop route cannot finish somewhere other than its start")
        if self.max_simultaneous_contracts is not None and self.max_simultaneous_contracts < 0:
            raise ValueError("max_simultaneous_contracts cannot be negative")

    def mandatory_system_ids(self, shipments: tuple[ActiveShipment, ...]) -> set[int]:
        """Include all obligations, even if the market snapshot no longer lists them."""
        return required_systems(
            self.start_system_id, self.required_system_ids, self.terminal_system_id, shipments
        )

    @property
    def intermediate_waypoints(self) -> frozenset[int]:
        """Required systems that are not already visited at departure or arrival."""
        return self.required_system_ids - {self.start_system_id, self.terminal_system_id}

    @property
    def terminal_system_id(self) -> int | None:
        """Return the required final system, or ``None`` for an unconstrained open route."""

        return self.start_system_id if self.return_to_start else self.finish_system_id


def required_systems(
    start: int, waypoints: frozenset[int], finish: int | None, shipments: tuple[ActiveShipment, ...]
) -> set[int]:
    systems = {start, *waypoints}
    if finish is not None:
        systems.add(finish)
    for shipment in shipments:
        systems.update(shipment.pending_system_ids)
    return systems


@dataclass(frozen=True, slots=True)
class ProblemScope:
    snapshot_fetched_at: datetime
    snapshot_compatibility_date: str
    sde_build_number: int
    scanned_region_ids: tuple[int, ...]
    public_couriers_seen: int
    eligible_contracts: int
    policy_exclusions: tuple[tuple[str, int], ...] = ()
    safe_reductions: tuple[tuple[str, int], ...] = ()
    heuristic_reductions: tuple[tuple[str, int], ...] = ()

    @property
    def is_untruncated(self) -> bool:
        return not self.heuristic_reductions
