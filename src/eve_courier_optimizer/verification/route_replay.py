"""Independently replay each candidate and verify every gate against the original graph."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from itertools import pairwise

from eve_courier_optimizer.domain import (
    ActionKind,
    ActiveShipment,
    CollateralMode,
    PlannedAction,
    PlannedVisit,
    PlannedWaypoint,
    PlanningConstraints,
    RoutableContract,
    RouteStep,
    TravelLeg,
    TravelLegKind,
    ValidationReport,
    planned_visits,
)
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph


@dataclass(frozen=True, slots=True)
class SimulationResult:
    problem: RouteProblem
    selected_contract_ids: tuple[int, ...]
    steps: tuple[RouteStep, ...]
    travel_legs: tuple[TravelLeg, ...]
    total_reward_units: int
    finish_seconds: int
    report: ValidationReport

    @property
    def visits(self) -> tuple[PlannedVisit, ...]:
        return planned_visits(self.travel_legs)


@dataclass(frozen=True, slots=True)
class VerifiedRoute:
    simulation: SimulationResult

    @property
    def selected_contract_ids(self) -> tuple[int, ...]:
        return self.simulation.selected_contract_ids

    def __post_init__(self) -> None:
        if not self.simulation.report.valid:
            raise ValueError("incumbent must pass independent route verification")

    @property
    def reward_units(self) -> int:
        return self.simulation.total_reward_units

    @property
    def quality(self) -> tuple[int, int]:
        return self.reward_units, -self.simulation.finish_seconds

    @classmethod
    def verify(
        cls,
        problem: RouteProblem,
        graph: UniverseGraph,
        visits: tuple[PlannedVisit, ...],
        selected_contract_ids: tuple[int, ...],
    ) -> VerifiedRoute:
        simulation = simulate_and_verify(problem, graph, visits, selected_contract_ids)
        if not simulation.report.valid:
            raise RuntimeError(
                "solver route failed independent verification: "
                + "; ".join(simulation.report.violations)
            )
        return cls(simulation)

    def require_problem(self, problem: RouteProblem) -> None:
        """A feasible reward floor is valid only for the problem that was independently replayed."""
        if self.simulation.problem != problem:
            raise ValueError("verified incumbent belongs to a different route problem")


@dataclass(frozen=True, slots=True)
class _Manifest:
    optional: dict[int, RoutableContract]
    active: dict[int, ActiveShipment]
    selected: set[int]

    def resolve(self, action: PlannedAction, violations: list[str]) -> RoutableContract | None:
        contract_id = action.contract_id
        shipment = self.active.get(contract_id)
        if shipment is not None:
            if action.action is ActionKind.PICKUP and shipment.picked:
                violations.append(f"active shipment {contract_id} cannot be picked up again")
                return None
            return shipment.contract

        contract = self.optional.get(contract_id)
        if contract is None:
            violations.append(f"action references unknown contract {contract_id}")
        elif contract_id not in self.selected:
            violations.append(f"action references unselected contract {contract_id}")
        return contract


@dataclass(slots=True)
class _SimulationState:
    """Values that change while the verifier replays a proposed route."""

    graph: UniverseGraph
    constraints: PlanningConstraints
    current_system_id: int
    elapsed_seconds: int
    cargo_load_units: int
    locked_collateral_units: int
    earned_reward_units: int
    picked_contract_ids: set[int]
    delivered_contract_ids: set[int]
    pickup_time_by_contract_id: dict[int, int]
    visited_system_ids: set[int]
    steps: list[RouteStep]
    travel_legs: list[TravelLeg]
    violations: list[str]
    action_sequence: int = 0

    def travel_to(
        self, system_id: int, kind: TravelLegKind, contract_id: int | None = None
    ) -> TravelLeg | None:
        path = self.graph.shortest_path(
            self.current_system_id, system_id, self.constraints.security
        )
        if path is None:
            return None

        travel = self.constraints.travel
        arrival = self.elapsed_seconds + (len(path) - 1) * travel.seconds_per_jump
        # Only pickups and deliveries require docking time.
        service = travel.service_seconds if contract_id is not None else 0
        leg = TravelLeg(
            sequence=len(self.travel_legs) + 1,
            kind=kind,
            from_system_id=self.current_system_id,
            to_system_id=system_id,
            arrival_seconds=arrival,
            completion_seconds=arrival + service,
            jump_path=path,
            contract_id=contract_id,
        )
        self.travel_legs.append(leg)
        self.visited_system_ids.update(path)
        self.elapsed_seconds = leg.completion_seconds
        self.current_system_id = system_id
        return leg


def _initial_simulation_state(
    graph: UniverseGraph, constraints: PlanningConstraints, manifest: _Manifest
) -> _SimulationState:
    # Active shipments already hold collateral. Locked mode also reserves every
    # selected listing at the snapshot. Rolling mode waits for pickup.
    cargo_load_units = sum(
        shipment.contract.volume_units for shipment in manifest.active.values() if shipment.picked
    )
    locked_collateral_units = sum(
        shipment.contract.collateral_units for shipment in manifest.active.values()
    )
    if constraints.collateral_mode is CollateralMode.LOCKED:
        locked_collateral_units += sum(
            manifest.optional[contract_id].collateral_units
            for contract_id in manifest.selected
            if contract_id in manifest.optional
        )

    return _SimulationState(
        graph=graph,
        constraints=constraints,
        current_system_id=constraints.start_system_id,
        elapsed_seconds=0,
        cargo_load_units=cargo_load_units,
        locked_collateral_units=locked_collateral_units,
        earned_reward_units=0,
        picked_contract_ids={
            contract_id for contract_id, shipment in manifest.active.items() if shipment.picked
        },
        delivered_contract_ids=set(),
        pickup_time_by_contract_id={},
        visited_system_ids={constraints.start_system_id},
        steps=[],
        travel_legs=[],
        violations=[],
    )


def _record_initial_limit_violations(
    state: _SimulationState,
) -> None:
    constraints = state.constraints
    if state.cargo_load_units > constraints.cargo_capacity_units:
        state.violations.append("initial cargo exceeds capacity")
    if state.locked_collateral_units > constraints.collateral_budget_units:
        state.violations.append("initial collateral exceeds budget")
    if (
        constraints.max_simultaneous_contracts is not None
        and len(state.picked_contract_ids - state.delivered_contract_ids)
        > constraints.max_simultaneous_contracts
    ):
        state.violations.append("initial simultaneous-contract limit exceeded")


def _visit_waypoint(
    waypoint: PlannedWaypoint, visit_sequence: int, state: _SimulationState
) -> bool:
    leg = state.travel_to(waypoint.system_id, TravelLegKind.WAYPOINT)
    if leg is None:
        state.violations.append(f"no permitted route to waypoint {visit_sequence}")
        return False
    if leg.arrival_seconds > state.constraints.horizon_seconds:
        state.violations.append(f"planning horizon exceeded at waypoint {visit_sequence}")
    return True


def _apply_pickup(
    contract: RoutableContract,
    active_shipment: ActiveShipment | None,
    arrival_seconds: int,
    state: _SimulationState,
) -> None:
    constraints = state.constraints
    contract_id = contract.contract_id
    if contract_id in state.picked_contract_ids:
        state.violations.append(f"contract {contract_id} picked up more than once")
    if contract_id in state.delivered_contract_ids:
        state.violations.append(f"contract {contract_id} picked up after delivery")

    state.picked_contract_ids.add(contract_id)
    state.pickup_time_by_contract_id[contract_id] = arrival_seconds
    state.cargo_load_units += contract.volume_units

    if constraints.collateral_mode is CollateralMode.ROLLING and active_shipment is None:
        state.locked_collateral_units += contract.collateral_units
        acceptance_time = constraints.snapshot_time + timedelta(seconds=arrival_seconds)
        if acceptance_time >= contract.date_expired:
            state.violations.append(f"contract {contract_id} accepted after listing expiry")


def _apply_delivery(
    contract: RoutableContract,
    active_shipment: ActiveShipment | None,
    completion_seconds: int,
    state: _SimulationState,
) -> None:
    constraints = state.constraints
    contract_id = contract.contract_id
    if contract_id not in state.picked_contract_ids:
        state.violations.append(f"contract {contract_id} delivered before pickup")
    if contract_id in state.delivered_contract_ids:
        state.violations.append(f"contract {contract_id} delivered more than once")

    state.delivered_contract_ids.add(contract_id)
    state.cargo_load_units -= contract.volume_units
    state.locked_collateral_units -= contract.collateral_units
    state.earned_reward_units += contract.reward_units

    if active_shipment is not None:
        deadline = active_shipment.deadline
    elif constraints.collateral_mode is CollateralMode.LOCKED:
        deadline = constraints.snapshot_time + timedelta(days=contract.days_to_complete)
    else:
        pickup_seconds = state.pickup_time_by_contract_id.get(contract_id)
        if pickup_seconds is None:
            # The missing pickup has already been recorded above. Without its time there is no
            # meaningful rolling deadline to check.
            return
        deadline = constraints.snapshot_time + timedelta(
            seconds=pickup_seconds, days=contract.days_to_complete
        )

    if constraints.snapshot_time + timedelta(seconds=completion_seconds) > deadline:
        contract_kind = "active shipment" if active_shipment is not None else "contract"
        state.violations.append(f"{contract_kind} {contract_id} misses its deadline")


def _record_action_limit_violations(
    state: _SimulationState,
) -> None:
    constraints = state.constraints
    action_sequence = state.action_sequence
    if not 0 <= state.cargo_load_units <= constraints.cargo_capacity_units:
        state.violations.append(f"cargo capacity violated after action {action_sequence}")
    if not 0 <= state.locked_collateral_units <= constraints.collateral_budget_units:
        state.violations.append(f"collateral budget violated after action {action_sequence}")
    if (
        constraints.max_simultaneous_contracts is not None
        and len(state.picked_contract_ids - state.delivered_contract_ids)
        > constraints.max_simultaneous_contracts
    ):
        state.violations.append(
            f"simultaneous-contract limit violated after action {action_sequence}"
        )
    if state.elapsed_seconds > constraints.horizon_seconds:
        state.violations.append(f"planning horizon exceeded at action {action_sequence}")


def _execute_contract_action(
    action: PlannedAction, state: _SimulationState, manifest: _Manifest
) -> bool:
    """Collect semantic errors and stop only if a leg cannot be travelled."""
    state.action_sequence += 1
    contract = manifest.resolve(action, state.violations)
    if contract is None:
        return True

    pickup = action.action is ActionKind.PICKUP
    leg = state.travel_to(
        contract.origin_system_id if pickup else contract.destination_system_id,
        TravelLegKind.PICKUP if pickup else TravelLegKind.DELIVERY,
        contract.contract_id,
    )
    if leg is None:
        state.violations.append(f"no permitted route to action {state.action_sequence}")
        return False

    shipment = manifest.active.get(contract.contract_id)
    if pickup:
        _apply_pickup(contract, shipment, leg.arrival_seconds, state)
    else:
        _apply_delivery(contract, shipment, leg.completion_seconds, state)
    _record_action_limit_violations(state)
    state.steps.append(
        RouteStep(
            sequence=state.action_sequence,
            action=action.action,
            contract_id=contract.contract_id,
            system_id=leg.to_system_id,
            location_id=contract.origin_location_id if pickup else contract.destination_location_id,
            arrival_seconds=leg.arrival_seconds,
            completion_seconds=leg.completion_seconds,
            cargo_after_units=state.cargo_load_units,
            collateral_after_units=state.locked_collateral_units,
            cumulative_reward_units=state.earned_reward_units,
            jump_path=leg.jump_path,
        )
    )
    return True


def _travel_to_required_finish(state: _SimulationState) -> None:
    terminal = state.constraints.terminal_system_id
    if terminal is None:
        return
    leg = state.travel_to(terminal, TravelLegKind.FINISH)
    if leg is None:
        state.violations.append("no permitted route to required finish system")
    elif leg.arrival_seconds > state.constraints.horizon_seconds:
        state.violations.append("planning horizon exceeded before required finish system")


def _record_route_completion_violations(state: _SimulationState, manifest: _Manifest) -> None:
    constraints = state.constraints
    graph = state.graph
    for leg in state.travel_legs:
        path = leg.jump_path
        if (
            not path
            or path[0] != leg.from_system_id
            or path[-1] != leg.to_system_id
            or any(not graph.system_allowed(system, constraints.security) for system in path)
            or any(end not in graph.adjacency[start] for start, end in pairwise(path))
        ):
            state.violations.append("route contains a missing or prohibited gate")
    missing_required_system_ids = constraints.required_system_ids - state.visited_system_ids
    if missing_required_system_ids:
        state.violations.append(
            "route does not visit every required system: "
            + ", ".join(str(system_id) for system_id in sorted(missing_required_system_ids))
        )
    if not manifest.selected.issubset(state.picked_contract_ids):
        state.violations.append("not every selected contract was picked up exactly once")
    if not manifest.selected.issubset(state.delivered_contract_ids):
        state.violations.append("not every selected contract was delivered")
    if manifest.active.keys() - state.delivered_contract_ids:
        state.violations.append("not every active shipment was delivered")
    if state.cargo_load_units != 0:
        state.violations.append("route finishes with non-empty courier cargo")
    if state.locked_collateral_units != 0:
        state.violations.append("route finishes with collateral still locked")


def simulate_and_verify(
    problem: RouteProblem,
    graph: UniverseGraph,
    visits: tuple[PlannedVisit, ...],
    selected_contract_ids: tuple[int, ...],
) -> SimulationResult:
    """Replay a proposed route and independently check every planning constraint."""

    manifest = _Manifest(
        optional={contract.contract_id: contract for contract in problem.contracts},
        active={shipment.contract.contract_id: shipment for shipment in problem.active_shipments},
        selected=set(selected_contract_ids),
    )
    state = _initial_simulation_state(graph, problem.constraints, manifest)
    if not manifest.selected.issubset(manifest.optional):
        state.violations.append("selected contract set contains an unknown optional contract")
    _record_initial_limit_violations(state)

    for sequence, visit in enumerate(visits, start=1):
        if isinstance(visit, PlannedWaypoint):
            if not _visit_waypoint(visit, sequence, state):
                break
        elif not _execute_contract_action(visit, state, manifest):
            break

    _travel_to_required_finish(state)
    _record_route_completion_violations(state, manifest)

    return SimulationResult(
        problem=problem,
        selected_contract_ids=selected_contract_ids,
        steps=tuple(state.steps),
        travel_legs=tuple(state.travel_legs),
        total_reward_units=state.earned_reward_units,
        finish_seconds=state.elapsed_seconds,
        report=ValidationReport(
            valid=not state.violations,
            violations=tuple(state.violations),
        ),
    )
