"""Translate EVE contracts and waypoints to dense native tasks and signed visit codes."""

from __future__ import annotations

from enum import IntEnum
from typing import NamedTuple

from eve_courier_optimizer._native import IndexedRouteProblem
from eve_courier_optimizer.domain import (
    ActionKind,
    CollateralMode,
    PlannedAction,
    PlannedVisit,
    PlannedWaypoint,
)
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.verification.route_replay import VerifiedRoute


class _TaskKind(IntEnum):
    """Wire values from TaskKind in native/indexed_route_problem.hpp."""

    OPTIONAL = 0
    ACCEPTED = 1
    ABOARD = 2
    WAYPOINT = 3


class TaskRow(NamedTuple):
    """Ordered fields consumed by the C++ IndexedRouteProblem constructor."""

    pickup: int
    delivery: int
    volume: int
    collateral: int
    reward: int
    latest_pickup: int
    delivery_limit: int
    kind: _TaskKind


class NativeProblem:
    """One indexed problem and the only mapping between its indices and domain IDs."""

    def __init__(self, problem: RouteProblem) -> None:
        self.problem = problem
        constraints = problem.constraints
        horizon = constraints.horizon_seconds
        rolling = constraints.collateral_mode == CollateralMode.ROLLING
        system_indices = {constraints.start_system_id: 0}
        for system in sorted(
            constraints.mandatory_system_ids(problem.active_shipments) | problem.endpoint_system_ids
        ):
            system_indices.setdefault(system, len(system_indices))
        self.visit_by_code: dict[int, PlannedVisit] = {}
        self.task_by_contract_id: dict[int, int] = {}
        tasks = self._tasks(system_indices)
        self.code_by_visit = {visit: code for code, visit in self.visit_by_code.items()}
        self._contract_id_by_task = {
            index: contract_id for contract_id, index in self.task_by_contract_id.items()
        }
        # A missing directed leg can never fit, even on an otherwise open route.
        unreachable = max(
            max(problem.jump_matrix.values(), default=0),
            horizon // constraints.travel.seconds_per_jump + 1,
        )
        matrix = [
            [problem.jump_matrix.get((a, b), unreachable) for b in system_indices]
            for a in system_indices
        ]
        parcel_limit = constraints.max_simultaneous_contracts
        finish = constraints.terminal_system_id
        try:
            self.indexed = IndexedRouteProblem(
                jump_distances=matrix,
                tasks=tasks,
                finish_system=system_indices[finish] if finish is not None else -1,
                horizon_seconds=horizon,
                seconds_per_jump=constraints.travel.seconds_per_jump,
                service_seconds=constraints.travel.service_seconds,
                parcel_limit=parcel_limit if parcel_limit is not None else len(tasks),
                cargo_capacity=constraints.cargo_capacity_units,
                collateral_budget=constraints.collateral_budget_units,
                rolling_collateral=rolling,
            )
        except (TypeError, OverflowError) as exc:
            raise ValueError("Planning inputs exceed the native integer range") from exc

    def _tasks(self, system_indices: dict[int, int]) -> list[TaskRow]:
        problem = self.problem
        constraints = problem.constraints
        horizon = constraints.horizon_seconds
        rolling = constraints.collateral_mode is CollateralMode.ROLLING
        tasks: list[TaskRow] = []
        active = sorted(problem.active_shipments, key=lambda s: s.deadline)
        shipment_by_id = {s.contract.contract_id: s for s in active}
        contracts = [s.contract for s in active] + sorted(
            problem.contracts, key=lambda j: -j.reward_units
        )
        if len({job.contract_id for job in contracts}) != len(contracts):
            raise ValueError("contracts cannot be both optional and active or have duplicate IDs")
        for system in sorted(constraints.intermediate_waypoints):
            index = system_indices[system]
            self.visit_by_code[len(tasks) + 1] = PlannedWaypoint(system)
            tasks.append(TaskRow(index, index, 0, 0, 0, horizon, horizon, _TaskKind.WAYPOINT))
        for job in contracts:
            contract_id = job.contract_id
            shipment = shipment_by_id.get(contract_id)
            visit_code = len(tasks) + 1
            if shipment is None:
                self.task_by_contract_id[contract_id] = visit_code - 1
                kind = _TaskKind.OPTIONAL
                delivery_limit = job.delivery_window_seconds
            else:
                kind = _TaskKind.ABOARD if shipment.picked else _TaskKind.ACCEPTED
                delivery_limit = shipment.last_delivery_second(constraints.snapshot_time)
            expiry = (
                job.last_pickup_second(constraints.snapshot_time)
                if rolling and not shipment
                else horizon
            )
            destination = system_indices[job.destination_system_id]
            origin = (
                destination if kind == _TaskKind.ABOARD else system_indices[job.origin_system_id]
            )
            tasks.append(
                TaskRow(
                    pickup=origin,
                    delivery=destination,
                    volume=job.volume_units,
                    collateral=job.collateral_units,
                    reward=job.reward_units,
                    latest_pickup=min(expiry, horizon),
                    delivery_limit=min(delivery_limit, horizon),
                    kind=kind,
                )
            )
            if kind != _TaskKind.ABOARD:
                self.visit_by_code[visit_code] = PlannedAction(ActionKind.PICKUP, contract_id)
            self.visit_by_code[-visit_code] = PlannedAction(ActionKind.DELIVERY, contract_id)
        return tasks

    def ranked_tasks(self) -> list[int]:
        order = [
            self.task_by_contract_id[s.contract.contract_id] for s in self.problem.rank_contracts()
        ]
        if len(order) != len(self.task_by_contract_id):
            order = list(self.task_by_contract_id.values())
        return order

    def tasks_for_contracts(self, ids: tuple[int, ...]) -> list[int]:
        return [self.task_by_contract_id[cid] for cid in ids]

    def encode_route(self, incumbent: VerifiedRoute) -> list[int] | None:
        incumbent.require_problem(self.problem)
        visits = incumbent.simulation.visits
        # A waypoint visited in transit has no explicit marker for reinsertion.
        if not self.problem.constraints.intermediate_waypoints.issubset(
            v.system_id for v in visits if isinstance(v, PlannedWaypoint)
        ) or any(v not in self.code_by_visit for v in visits):
            return None
        return [self.code_by_visit[v] for v in visits]

    def decode_route(self, route: list[int]) -> tuple[tuple[PlannedVisit, ...], tuple[int, ...]]:
        visits = tuple(self.visit_by_code[code] for code in route)
        selected = tuple(
            sorted(
                v.contract_id
                for v in visits
                if isinstance(v, PlannedAction)
                and v.action == ActionKind.PICKUP
                and v.contract_id in self.task_by_contract_id
            )
        )
        return visits, selected

    def contract_ids_for_tasks(self, indices: list[int]) -> tuple[int, ...]:
        """Convert an optional task proposal back to EVE contract IDs."""
        return tuple(self._contract_id_by_task[index] for index in indices)
