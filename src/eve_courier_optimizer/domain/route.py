"""Planned visits, replayed travel and the reward certificate."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ActionKind(StrEnum):
    PICKUP = "pickup"
    DELIVERY = "delivery"


@dataclass(frozen=True, slots=True)
class PlannedAction:
    action: ActionKind
    contract_id: int


@dataclass(frozen=True, slots=True)
class PlannedWaypoint:
    system_id: int


type PlannedVisit = PlannedAction | PlannedWaypoint


class TravelLegKind(StrEnum):
    PICKUP = "pickup"
    DELIVERY = "delivery"
    WAYPOINT = "waypoint"
    FINISH = "finish"


class SolverStatus(StrEnum):
    TIME_LIMIT = "TIME_LIMIT"
    NATIVE_LIMIT = "NATIVE_LIMIT"
    RESOURCE_BOUND_MATCHED = "RESOURCE_BOUND_MATCHED"
    TRIVIAL_BOUND_MATCHED = "TRIVIAL_BOUND_MATCHED"
    NATIVE_COLLATERAL_OPTIMAL = "NATIVE_COLLATERAL_OPTIMAL"
    SINGLE_LANE_PACKING_OPTIMAL = "SINGLE_LANE_PACKING_OPTIMAL"
    SINGLE_LANE_PACKING_INFEASIBLE = "SINGLE_LANE_PACKING_INFEASIBLE"
    NATIVE_OPTIMAL = "NATIVE_OPTIMAL"
    NATIVE_INFEASIBLE = "NATIVE_INFEASIBLE"
    TRIP_FLOW_BOUND = "TRIP_FLOW_BOUND"
    TRIP_FLOW_BOUND_MATCHED = "TRIP_FLOW_BOUND_MATCHED"
    TRIP_FLOW_INFEASIBLE = "TRIP_FLOW_INFEASIBLE"


class ProofStatus(StrEnum):
    PROVEN_OPTIMAL = "proven_optimal"
    PROVEN_INFEASIBLE = "proven_infeasible"
    FEASIBLE_NOT_PROVEN = "feasible_not_proven"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class RouteStep:
    sequence: int
    action: ActionKind
    contract_id: int
    system_id: int
    location_id: int
    arrival_seconds: int
    completion_seconds: int
    cargo_after_units: int
    collateral_after_units: int
    cumulative_reward_units: int
    jump_path: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class TravelLeg:
    sequence: int
    kind: TravelLegKind
    from_system_id: int
    to_system_id: int
    arrival_seconds: int
    completion_seconds: int
    jump_path: tuple[int, ...]
    contract_id: int | None = None


def planned_visits(legs: tuple[TravelLeg, ...]) -> tuple[PlannedVisit, ...]:
    visits: list[PlannedVisit] = []
    for leg in legs:
        if leg.kind is TravelLegKind.WAYPOINT:
            visits.append(PlannedWaypoint(leg.to_system_id))
        elif leg.kind in {TravelLegKind.PICKUP, TravelLegKind.DELIVERY}:
            if leg.contract_id is None:
                raise ValueError("courier travel leg requires a contract ID")
            visits.append(PlannedAction(ActionKind(leg.kind.value), leg.contract_id))
    return tuple(visits)


@dataclass(frozen=True, slots=True)
class OptimalityCertificate:
    status: ProofStatus
    solver_status: SolverStatus
    objective_units: int | None
    best_bound_units: int | None
    absolute_gap_units: int | None
    relative_gap: float | None
    problem_sha256: str
    solver_name: str
    solver_version: str
    wall_time_seconds: float
    branches: int
    conflicts: int
    scope_untruncated: bool
    feasibility_verified: bool
    independent_reference_verified: bool
    claim: str
    trip_flow_status: str | None = None
    trip_flow_bound_units: int | None = None
    trip_flow_seconds: float = 0.0
    trip_flow_systems: int = 0
    incompatibility_pairs: int = 0
    incompatibility_cliques: int = 0
    native_search_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class SolveResult:
    selected_contract_ids: tuple[int, ...]
    route: tuple[RouteStep, ...]
    total_reward_units: int
    finish_seconds: int
    certificate: OptimalityCertificate
    travel_legs: tuple[TravelLeg, ...] = ()


@dataclass(frozen=True, slots=True)
class ValidationReport:
    valid: bool
    violations: tuple[str, ...]
