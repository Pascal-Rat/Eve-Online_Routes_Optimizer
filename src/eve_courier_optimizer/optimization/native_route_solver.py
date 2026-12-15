"""Translate one immutable planning problem to dense C++ indices and replay every answer."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from enum import IntEnum
from typing import TYPE_CHECKING, NamedTuple

from eve_courier_optimizer._native import IndexedRouteProblem
from eve_courier_optimizer.domain import (
    ActionKind,
    CollateralMode,
    PlannedAction,
    PlannedVisit,
    PlannedWaypoint,
)
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import VerifiedRoute

if TYPE_CHECKING:
    from eve_courier_optimizer._bounds import TripFlowBound


@dataclass(frozen=True, slots=True)
class RewardSearchResult:
    """An improved route and a proven ceiling can arrive independently."""

    objective_units: int | None
    upper_bound_units: int | None
    visits: tuple[PlannedVisit, ...]
    selected_contract_ids: tuple[int, ...]
    complete: bool
    explored_states: int
    wall_time_seconds: float
    strategy: str = ""


class CollateralBound(NamedTuple):
    upper_bound_units: int
    proposed_contract_ids: tuple[int, ...]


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


MAX_SEARCH_SECONDS = 86_400.0


def _remaining_seconds(deadline: float) -> float:
    return min(MAX_SEARCH_SECONDS, max(0.0, deadline - time.perf_counter()))


class NativeRouteSolver:
    """Translate contract IDs and planned visits to dense C++ task indices and back."""

    def __init__(
        self,
        problem: RouteProblem,
        graph: UniverseGraph,
        indexed_problem: IndexedRouteProblem,
        visit_by_code: dict[int, PlannedVisit],
        task_by_contract_id: dict[int, int],
    ) -> None:
        self.problem = problem
        self.graph = graph
        self.indexed_problem = indexed_problem
        self.trip_flow_skip_reason = indexed_problem.trip_flow_skip_reason
        self._infeasible_selections: list[list[int]] = []
        self.visit_by_code = visit_by_code
        self.code_by_visit = {visit: code for code, visit in visit_by_code.items()}
        self.task_by_contract_id = task_by_contract_id
        self._contract_id_by_task = {
            index: contract_id for contract_id, index in task_by_contract_id.items()
        }

    @classmethod
    def from_problem(cls, problem: RouteProblem, graph: UniverseGraph) -> NativeRouteSolver:
        constraints = problem.constraints
        horizon = constraints.horizon_seconds
        rolling = constraints.collateral_mode == CollateralMode.ROLLING
        system_indices = {constraints.start_system_id: 0}
        for system in sorted(
            constraints.mandatory_system_ids(problem.active_shipments) | problem.endpoint_system_ids
        ):
            system_indices.setdefault(system, len(system_indices))
        tasks: list[TaskRow] = []
        visit_by_code: dict[int, PlannedVisit] = {}
        task_by_contract_id: dict[int, int] = {}
        active = sorted(problem.active_shipments, key=lambda s: s.deadline)
        shipment_by_id = {s.contract.contract_id: s for s in active}
        contracts = [s.contract for s in active] + sorted(
            problem.contracts, key=lambda j: -j.reward_units
        )
        if len({job.contract_id for job in contracts}) != len(contracts):
            raise ValueError("contracts cannot be both optional and active or have duplicate IDs")
        for system in sorted(constraints.intermediate_waypoints):
            index = system_indices[system]
            visit_by_code[len(tasks) + 1] = PlannedWaypoint(system)
            tasks.append(TaskRow(index, index, 0, 0, 0, horizon, horizon, _TaskKind.WAYPOINT))
        for job in contracts:
            contract_id = job.contract_id
            shipment = shipment_by_id.get(contract_id)
            visit_code = len(tasks) + 1
            if shipment is None:
                task_by_contract_id[contract_id] = visit_code - 1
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
                visit_by_code[visit_code] = PlannedAction(ActionKind.PICKUP, contract_id)
            visit_by_code[-visit_code] = PlannedAction(ActionKind.DELIVERY, contract_id)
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
            indexed_problem = IndexedRouteProblem(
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
        return cls(problem, graph, indexed_problem, visit_by_code, task_by_contract_id)

    def _decode_route(self, route: list[int]) -> tuple[tuple[PlannedVisit, ...], tuple[int, ...]]:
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

    def build_initial_route(self, *, deadline: float = math.inf) -> VerifiedRoute | None:
        order = [
            self.task_by_contract_id[s.contract.contract_id] for s in self.problem.rank_contracts()
        ]
        if len(order) != len(self.task_by_contract_id):
            order = list(self.task_by_contract_id.values())
        route = self.indexed_problem.build_initial_route(order, _remaining_seconds(deadline))
        return (
            None
            if route is None
            else VerifiedRoute.verify(self.problem, self.graph, *self._decode_route(route))
        )

    def compute_collateral_bound(self, seconds: float) -> CollateralBound | None:
        result = self.indexed_problem.compute_collateral_bound(min(MAX_SEARCH_SECONDS, seconds))
        if result is None:
            return None
        ceiling, indices = result
        return CollateralBound(ceiling, self.contract_ids_for_tasks(indices))

    def contract_ids_for_tasks(self, indices: list[int]) -> tuple[int, ...]:
        """Convert an optional task proposal back to EVE contract IDs."""
        return tuple(self._contract_id_by_task[index] for index in indices)

    @property
    def infeasible_selection_count(self) -> int:
        return len(self._infeasible_selections)

    def compute_trip_flow_bound(
        self,
        incumbent: VerifiedRoute | None,
        *,
        deadline: float,
        limit: float,
        seed: int,
        workers: int,
        log: bool,
    ) -> TripFlowBound:
        from eve_courier_optimizer._bounds import compute_trip_flow_bound

        visits = None
        if incumbent is not None:
            incumbent.require_problem(self.problem)
            visits = [self.code_by_visit[v] for v in incumbent.simulation.visits]
        seconds = min(limit, _remaining_seconds(deadline))
        return compute_trip_flow_bound(
            self.indexed_problem,
            visits,
            seconds,
            seed & 0x7FFFFFFF,
            workers,
            log,
            self._infeasible_selections,
        )

    def _reward_floor(self, incumbent: VerifiedRoute | None) -> int:
        if incumbent is None:
            return -1
        incumbent.require_problem(self.problem)
        return incumbent.quality[0]

    def solve_single_lane(
        self, incumbent: VerifiedRoute | None, seconds: float
    ) -> RewardSearchResult | None:
        start = time.perf_counter()
        result = self.indexed_problem.solve_single_lane(
            self._reward_floor(incumbent), min(MAX_SEARCH_SECONDS, seconds)
        )
        return self._decode_search_result(start, result) if result is not None else None

    def maximize_reward(
        self, incumbent: VerifiedRoute | None, seconds: float, workers: int = 1
    ) -> RewardSearchResult:
        start = time.perf_counter()
        result, self._infeasible_selections, strategy = self.indexed_problem.maximize_reward(
            self._reward_floor(incumbent), min(MAX_SEARCH_SECONDS, seconds), workers
        )
        return self._decode_search_result(start, result, strategy)

    def _decode_search_result(
        self,
        start: float,
        result: tuple[bool, int, list[int] | None, int],
        strategy: str = "single lane",
    ) -> RewardSearchResult:
        complete, reward, route, states = result
        visits, ids = self._decode_route(route) if route is not None else ((), ())
        return RewardSearchResult(
            reward if route is not None else None,
            reward if complete and reward >= 0 else None,
            visits,
            ids,
            complete,
            states,
            time.perf_counter() - start,
            strategy,
        )

    def minimize_manifest_jumps(
        self, incumbent: VerifiedRoute, seconds: float
    ) -> tuple[VerifiedRoute, bool]:
        """Minimize jumps for a fixed manifest without changing its reward proof."""
        incumbent.require_problem(self.problem)
        selected = sorted(self.task_by_contract_id[cid] for cid in incumbent.selected_contract_ids)
        jumps = sum(len(leg.jump_path) - 1 for leg in incumbent.simulation.travel_legs)
        complete, route = self.indexed_problem.minimize_manifest_jumps(
            selected, jumps, min(MAX_SEARCH_SECONDS, seconds)
        )
        if route is None:
            return incumbent, complete
        shorter = VerifiedRoute.verify(self.problem, self.graph, *self._decode_route(route))
        if set(shorter.selected_contract_ids) != set(incumbent.selected_contract_ids):
            raise RuntimeError("duration refinement changed the selected contracts")
        return shorter, complete

    def improve_route(
        self,
        incumbent: VerifiedRoute | None,
        proposal: tuple[int, ...],
        *,
        ceiling: int,
        seed: int,
        deadline: float,
    ) -> VerifiedRoute | None:
        if not incumbent or time.perf_counter() >= deadline:
            return incumbent
        incumbent.require_problem(self.problem)
        # An independently verified incumbent can visit a waypoint in transit.
        # Keep such a route unchanged if it has no explicit marker for reinsertion.
        if not self.problem.constraints.intermediate_waypoints.issubset(
            v.system_id for v in incumbent.simulation.visits if isinstance(v, PlannedWaypoint)
        ):
            return incumbent
        if any(visit not in self.code_by_visit for visit in incumbent.simulation.visits):
            return incumbent
        route = [self.code_by_visit[v] for v in incumbent.simulation.visits]
        preferred = [
            self.task_by_contract_id[cid] for cid in proposal if cid in self.task_by_contract_id
        ]
        answer = self.indexed_problem.improve_route(
            route, preferred, min(ceiling, 1 << 62), seed & 0xFFFFFFFF, _remaining_seconds(deadline)
        )
        if answer is None or answer == route:
            return incumbent
        improved = VerifiedRoute.verify(self.problem, self.graph, *self._decode_route(answer))
        return improved if improved.quality > incumbent.quality else incumbent
