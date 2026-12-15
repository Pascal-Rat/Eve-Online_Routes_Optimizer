"""Exact pickup/delivery circuit, event resources, and assignment extraction."""

from __future__ import annotations

from itertools import pairwise

from ortools.sat.python import cp_model

# OR-Tools 9.15 leaves the variadic only_enforce_if overload untyped. The narrow
# ignores cover that signature; these calls use typed Boolean decision variables.
from eve_courier_optimizer.domain import (
    CollateralMode,
    PlannedVisit,
)
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.verification.route_replay import VerifiedRoute
from tests.oracle.capacity import (
    add_locked_collateral,
    add_resource_work_bounds,
)
from tests.oracle.events import END, START, EventCatalog
from tests.oracle.reward import reward_variable
from tests.oracle.selection_bounds import (
    SelectionCuts,
    add_selection_cuts,
)


class PickupDeliveryModel:
    """One optional-event circuit with explicit time, cargo, collateral, and parcel state."""

    start_node_id = START
    end_node_id = END

    def __init__(
        self,
        problem: RouteProblem,
        *,
        selection_cuts: SelectionCuts | None = None,
    ) -> None:
        self.problem = problem
        self.constraints = problem.constraints
        self.catalog = EventCatalog(problem)
        self.events = self.catalog.events
        self.model = cp_model.CpModel()
        self.selection_cuts = selection_cuts or SelectionCuts((), ())
        self.earliest_arrivals, self.latest_arrivals = self.catalog.arrival_windows(problem)

        self._add_circuit()
        add_selection_cuts(self.model, self.contract_is_selected, self.selection_cuts)
        self._create_event_state()
        self._propagate_route_resources()
        self._add_contract_constraints()
        self._maximize_reward()

    @property
    def finish_time_seconds(self) -> cp_model.IntVar:
        return self.arrival[self.end_node_id]

    def _add_circuit(self) -> None:
        self.contract_is_selected = {
            contract.contract_id: self.model.new_bool_var(f"select_{contract.contract_id}")
            for contract in self.problem.contracts
        }
        self.arc_is_used: dict[tuple[int, int], cp_model.IntVar] = {}
        circuit_arc_definitions: list[tuple[int, int, cp_model.IntVar]] = []
        self.event_is_skipped: dict[int, cp_model.IntVar] = {}

        # AddCircuit expects a cycle. This always-on artificial arc turns the desired start-to-end
        # path into a cycle without representing real travel or consuming time.
        end_to_start_arc_is_used = self.model.new_bool_var("end_to_start")
        self.model.add(end_to_start_arc_is_used == 1)
        self.arc_is_used[(END, START)] = end_to_start_arc_is_used
        circuit_arc_definitions.append((END, START, end_to_start_arc_is_used))

        for event in self.events[2:]:
            node = event.node_id
            if event.is_optional:
                assert event.contract_id is not None
                skipped = self.model.new_bool_var(f"skip_{event.label}")
                self.model.add(skipped + self.contract_is_selected[event.contract_id] == 1)
            else:
                # A forbidden self-loop keeps even unreachable mandatory nodes in AddCircuit.
                skipped = self.model.new_bool_var(f"forbid_skip_{event.label}")
                self.model.add(skipped == 0)
            self.event_is_skipped[node] = skipped
            circuit_arc_definitions.append((node, node, skipped))

        # Build the conflict lookup once, outside the quadratic arc loop.
        conflicts: dict[int, set[int]] = {}
        for left, right in self.selection_cuts.pairs:
            conflicts.setdefault(left, set()).add(right)
            conflicts.setdefault(right, set()).add(left)
        pickup_before = self.catalog.pickup_by_delivery
        pickup_nodes = set(pickup_before.values())
        for source in self.events:
            u = source.node_id
            if u == END:
                continue
            forbidden = (
                conflicts.get(source.contract_id) if source.contract_id is not None else None
            )
            earliest_departure = self.earliest_arrivals[u] + source.service_seconds
            for target in self.events:
                v = target.node_id
                if v == START or u == v or (forbidden and target.contract_id in forbidden):
                    continue
                # A delivery cannot be first, a pending pickup cannot be last,
                # and no delivery can lead back to its own pickup.
                if (
                    (u == START and v in pickup_before)
                    or (u in pickup_nodes and v == END)
                    or pickup_before.get(u) == v
                ):
                    continue
                travel = self.problem.travel_seconds(source.system_id, target.system_id)
                if travel is None or earliest_departure + travel > self.latest_arrivals[v]:
                    continue
                used = self.model.new_bool_var(f"arc_{u}_{v}")
                self.arc_is_used[u, v] = used
                circuit_arc_definitions.append((u, v, used))
        self.model.add_circuit(circuit_arc_definitions)

    def _create_event_state(self) -> None:
        self.arrival = [
            self.model.new_int_var(0, self.constraints.horizon_seconds, f"arrival_{event.node_id}")
            for event in self.events
        ]
        self.order = [
            self.model.new_int_var(0, len(self.events), f"order_{event.node_id}")
            for event in self.events
        ]
        self.model.add(self.arrival[START] == 0)
        self.model.add(self.order[START] == 0)

        # Preserve event order, including committed pickups before committed deliveries.
        for job in self.problem.contracts:
            selected = self.contract_is_selected[job.contract_id]
            for node in (
                self.catalog.pickups[job.contract_id],
                self.catalog.deliveries[job.contract_id],
            ):
                self.model.add(  # pyright: ignore[reportUnknownMemberType]
                    self.arrival[node] >= self.earliest_arrivals[node]
                ).only_enforce_if(selected)
                self.model.add(  # pyright: ignore[reportUnknownMemberType]
                    self.arrival[node] <= self.latest_arrivals[node]
                ).only_enforce_if(selected)
        active = self.problem.active_shipments
        for node in (
            *(self.catalog.pickups[s.contract.contract_id] for s in active if not s.picked),
            *(self.catalog.deliveries[s.contract.contract_id] for s in active),
            *self.catalog.waypoints.values(),
        ):
            self.model.add(self.arrival[node] >= self.earliest_arrivals[node])
            self.model.add(self.arrival[node] <= self.latest_arrivals[node])

        self.cargo = self._resource(
            "cargo", self.constraints.cargo_capacity_units, self.problem.initial_cargo_units
        )
        parcel_limit = self.constraints.max_simultaneous_contracts
        self.parcels = (
            self._resource("parcels", parcel_limit, self.problem.initial_parcel_count)
            if parcel_limit is not None
            else None
        )
        self.collateral: list[cp_model.IntVar] | None = None
        if self.constraints.collateral_mode is CollateralMode.ROLLING:
            self.collateral = self._resource(
                "collateral",
                self.constraints.collateral_budget_units,
                self.problem.initial_collateral_units,
            )
        else:
            add_locked_collateral(self.model, self.problem, self.contract_is_selected)

        if self.constraints.travel.service_seconds > 0:
            # Every selected optional contract contributes exactly two serviced actions. This simple
            # route-independent inequality is redundant with exact time propagation but materially
            # strengthens the relaxation on dense candidate sets.
            self.model.add(
                self.constraints.travel.service_seconds
                * (
                    self.problem.mandatory_action_count
                    + 2 * sum(self.contract_is_selected.values())
                )
                <= self.constraints.horizon_seconds
            )

    def _resource(self, name: str, capacity: int, initial: int) -> list[cp_model.IntVar]:
        values = [
            self.model.new_int_var(0, capacity, f"{name}_{event.node_id}") for event in self.events
        ]
        self.model.add(values[START] == initial)
        self.model.add(values[END] == 0)
        return values

    def _propagate_route_resources(self) -> None:
        route_travel_time_terms: list[cp_model.LinearExpr] = []
        for (u, v), used in self.arc_is_used.items():
            if u == END:
                continue
            source, target = self.events[u], self.events[v]
            travel = self.problem.travel_seconds(source.system_id, target.system_id)
            assert travel is not None
            if travel:
                route_travel_time_terms.append(travel * used)
            self.model.add(  # pyright: ignore[reportUnknownMemberType]
                self.arrival[v] == self.arrival[u] + source.service_seconds + travel
            ).only_enforce_if(used)
            self.model.add(  # pyright: ignore[reportUnknownMemberType]
                self.order[v] == self.order[u] + 1
            ).only_enforce_if(used)
            self.model.add(  # pyright: ignore[reportUnknownMemberType]
                self.cargo[v] == self.cargo[u] + target.cargo_delta
            ).only_enforce_if(used)
            if self.parcels is not None:
                self.model.add(  # pyright: ignore[reportUnknownMemberType]
                    self.parcels[v] == self.parcels[u] + target.parcel_delta
                ).only_enforce_if(used)
            if self.collateral is not None:
                self.model.add(  # pyright: ignore[reportUnknownMemberType]
                    self.collateral[v] == self.collateral[u] + target.collateral_delta
                ).only_enforce_if(used)

        # This redundant equality exposes the complete travel budget to the linear relaxation.
        self.model.add(
            self.arrival[END]
            == sum(route_travel_time_terms)
            + self.constraints.travel.service_seconds
            * (self.problem.mandatory_action_count + 2 * sum(self.contract_is_selected.values()))
        )

    def _add_contract_constraints(self) -> None:
        """Order each pair and enforce its acceptance and delivery windows."""
        service = self.constraints.travel.service_seconds
        for job in self.problem.contracts:
            selected = self.contract_is_selected[job.contract_id]
            pickup = self.catalog.pickups[job.contract_id]
            drop = self.catalog.deliveries[job.contract_id]
            travel = self.problem.travel_seconds(job.origin_system_id, job.destination_system_id)
            assert travel is not None
            self.model.add(  # pyright: ignore[reportUnknownMemberType]
                self.order[drop] >= self.order[pickup] + 1
            ).only_enforce_if(selected)
            # Even with interleaved jobs the direct haul is a lower bound.
            self.model.add(  # pyright: ignore[reportUnknownMemberType]
                self.arrival[drop] >= self.arrival[pickup] + service + travel
            ).only_enforce_if(selected)
            deadline = self.events[drop].latest_completion
            if deadline is not None:
                self.model.add(  # pyright: ignore[reportUnknownMemberType]
                    self.arrival[drop] + service <= deadline
                ).only_enforce_if(selected)
            else:
                # The rolling delivery clock starts on arrival at pickup.
                expiry = self.events[pickup].latest_completion
                assert expiry is not None
                self.model.add(  # pyright: ignore[reportUnknownMemberType]
                    self.arrival[pickup] <= expiry - service
                ).only_enforce_if(selected)
                self.model.add(  # pyright: ignore[reportUnknownMemberType]
                    self.arrival[drop] + service
                    <= self.arrival[pickup] + job.delivery_window_seconds
                ).only_enforce_if(selected)

        for shipment in self.problem.active_shipments:
            job = shipment.contract
            drop = self.catalog.deliveries[job.contract_id]
            if not shipment.picked:
                pickup = self.catalog.pickups[job.contract_id]
                self.model.add(self.order[drop] >= self.order[pickup] + 1)
                travel = self.problem.travel_seconds(
                    job.origin_system_id, job.destination_system_id
                )
                if travel is not None:
                    self.model.add(self.arrival[drop] >= self.arrival[pickup] + service + travel)
            deadline = self.events[drop].latest_completion
            assert deadline is not None
            self.model.add(self.arrival[drop] + service <= deadline)

    def _maximize_reward(self) -> None:
        self.total_reward_units = reward_variable(
            self.model, self.problem, self.contract_is_selected, name="total_reward"
        )
        add_resource_work_bounds(self.model, self.problem, self.contract_is_selected)
        self.model.maximize(self.total_reward_units)

    def install_incumbent(self, incumbent: VerifiedRoute) -> None:
        """Install a complete assignment and a hard reward floor from a verified route."""
        incumbent.require_problem(self.problem)
        nodes = self.catalog.incumbent_nodes(incumbent.simulation.visits)
        selected_ids = incumbent.selected_contract_ids
        visited = set(nodes)
        used_arcs = set(pairwise(nodes))
        used_arcs.add((self.end_node_id, self.start_node_id))
        if not used_arcs <= self.arc_is_used.keys():
            raise RuntimeError("verified incumbent uses an arc removed from the exact model")
        self.model.clear_hints()  # type: ignore[no-untyped-call]
        selected_set = set(selected_ids)
        for contract_id, variable in self.contract_is_selected.items():
            self.model.add_hint(variable, int(contract_id in selected_set))
        for node, variable in self.event_is_skipped.items():
            self.model.add_hint(variable, int(node not in visited))
        for arc, variable in self.arc_is_used.items():
            self.model.add_hint(variable, int(arc in used_arcs))
        arrival, order, cargo, parcels, collateral = ([0] * len(self.events) for _ in range(5))
        problem = self.problem
        cargo[START] = problem.initial_cargo_units
        parcels[START] = problem.initial_parcel_count
        collateral[START] = problem.initial_collateral_units
        for previous, node in pairwise(nodes):
            source, target = self.events[previous], self.events[node]
            seconds = problem.travel_seconds(source.system_id, target.system_id)
            assert seconds is not None
            arrival[node] = arrival[previous] + seconds + source.service_seconds
            order[node] = order[previous] + 1
            cargo[node] = cargo[previous] + target.cargo_delta
            parcels[node] = parcels[previous] + target.parcel_delta
            collateral[node] = collateral[previous] + target.collateral_delta
        for variables, values in (
            (self.arrival, arrival),
            (self.order, order),
            (self.cargo, cargo),
            (self.parcels, parcels),
            (self.collateral, collateral),
        ):
            if variables is not None:
                for variable, value in zip(variables, values, strict=True):
                    self.model.add_hint(variable, value)
        reward = incumbent.simulation.total_reward_units
        self.model.add_hint(self.total_reward_units, reward)
        self.model.add(self.total_reward_units >= reward)

    def extract(
        self,
        solver: cp_model.CpSolver,
    ) -> tuple[tuple[PlannedVisit, ...], tuple[int, ...]]:
        selected_contract_ids = tuple(
            sorted(
                contract_id
                for contract_id, is_contract_selected in self.contract_is_selected.items()
                if solver.value(is_contract_selected)
            )
        )
        successor_node_by_node_id: dict[int, int] = {}
        for (source_node_id, destination_node_id), is_arc_used in self.arc_is_used.items():
            if solver.value(is_arc_used):
                successor_node_by_node_id[source_node_id] = destination_node_id
        visits: list[PlannedVisit] = []
        current_node_id = self.start_node_id
        visited_node_ids = {current_node_id}
        while True:
            next_node_id = successor_node_by_node_id.get(current_node_id)
            if next_node_id is None:
                raise RuntimeError(f"solver route has no successor for node {current_node_id}")
            if next_node_id == self.end_node_id:
                break
            if next_node_id in visited_node_ids:
                raise RuntimeError("solver route contains a cycle before the end node")
            visited_node_ids.add(next_node_id)
            event = self.events[next_node_id]
            if event.visit is None:
                raise RuntimeError("unexpected terminal inside solver route")
            visits.append(event.visit)
            current_node_id = next_node_id
        return tuple(visits), selected_contract_ids


def optimal_reward(problem: RouteProblem, *, seconds: float | None = None) -> int | None:
    """Require an independent proof for each small instance under test."""
    reference = PickupDeliveryModel(problem)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    if seconds is not None:
        solver.parameters.max_time_in_seconds = seconds
    status = solver.solve(reference.model)
    if status == cp_model.INFEASIBLE:
        return None
    if status in {cp_model.UNKNOWN, cp_model.FEASIBLE}:
        raise TimeoutError("independent model did not finish its proof")
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"independent model failed with {status}")
    return solver.value(reference.total_reward_units)
