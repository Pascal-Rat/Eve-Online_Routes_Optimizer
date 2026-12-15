"""Immutable inputs to the route optimizer, including exact gate distances."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from eve_courier_optimizer.domain import (
    ActiveShipment,
    ContractSnapshot,
    PlanningConstraints,
    ProblemScope,
    RoutableContract,
    ShipmentLoad,
)
from eve_courier_optimizer.routing.candidates import (
    SingleContractScore,
    rank_by_reward_rate,
    select_candidates,
)
from eve_courier_optimizer.routing.universe import UniverseGraph


@dataclass(frozen=True, slots=True)
class RouteProblem:
    """Eligible couriers, mandatory obligations, and their permitted shortest-path distances."""

    constraints: PlanningConstraints
    contracts: tuple[RoutableContract, ...]
    scope: ProblemScope
    jump_matrix: Mapping[tuple[int, int], int]
    scores: tuple[SingleContractScore, ...]
    active_shipments: tuple[ActiveShipment, ...] = ()

    initial_load: ShipmentLoad = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "initial_load", ShipmentLoad.from_shipments(self.active_shipments))
        object.__setattr__(self, "jump_matrix", MappingProxyType(dict(self.jump_matrix)))

    def __reduce__(self) -> tuple[object, tuple[object, ...]]:
        # Spawn workers reconstruct an owned read-only matrix; mapping proxies cannot be pickled.
        return type(self), (
            self.constraints,
            self.contracts,
            self.scope,
            dict(self.jump_matrix),
            self.scores,
            self.active_shipments,
        )

    @property
    def committed_reward_units(self) -> int:
        return self.initial_load.reward_units

    @property
    def initial_cargo_units(self) -> int:
        return self.initial_load.cargo_units

    @property
    def initial_collateral_units(self) -> int:
        return self.initial_load.collateral_units

    @property
    def initial_parcel_count(self) -> int:
        return self.initial_load.parcel_count

    @property
    def mandatory_action_count(self) -> int:
        return sum(1 if s.picked else 2 for s in self.active_shipments)

    @property
    def impossible_start(self) -> bool:
        """Initial loads and reachability alone can rule out every route."""
        c = self.constraints
        return (
            self.initial_cargo_units > c.cargo_capacity_units
            or self.initial_collateral_units > c.collateral_budget_units
            or (
                c.max_simultaneous_contracts is not None
                and self.initial_parcel_count > c.max_simultaneous_contracts
            )
            or any(
                (c.start_system_id, system) not in self.jump_matrix
                for system in c.mandatory_system_ids(self.active_shipments)
            )
        )

    @classmethod
    def from_snapshot(
        cls,
        snapshot: ContractSnapshot,
        graph: UniverseGraph,
        constraints: PlanningConstraints,
        *,
        active_shipments: tuple[ActiveShipment, ...] = (),
        excluded_contract_ids: frozenset[int] = frozenset(),
        max_candidates: int | None = None,
    ) -> RouteProblem:
        """Apply declared policy exclusions and only mathematically safe reductions by default.

        ``max_candidates`` is deliberately opt-in. If used, the resulting certificate is marked as
        truncated and therefore cannot claim global optimality over the full eligible snapshot.
        """

        pool = select_candidates(
            snapshot,
            graph,
            constraints,
            active_shipments=active_shipments,
            excluded_contract_ids=excluded_contract_ids,
            max_candidates=max_candidates,
        )
        jobs = tuple(score.contract for score in pool.scores)
        endpoints = _endpoints(jobs)
        required = constraints.mandatory_system_ids(active_shipments)
        return cls(
            constraints=constraints,
            contracts=jobs,
            scope=pool.scope,
            active_shipments=active_shipments,
            scores=pool.scores,
            jump_matrix=graph.jump_matrix(required | endpoints, constraints.security),
        )

    def rank_contracts(self) -> tuple[SingleContractScore, ...]:
        return rank_by_reward_rate(self.scores)

    @property
    def endpoint_system_ids(self) -> set[int]:
        return _endpoints(self.contracts)

    def travel_seconds(self, source: int | None, destination: int | None) -> int | None:
        """An open finish costs zero. An unreachable leg has no finite duration."""
        if destination is None:
            return 0
        if source is None:
            return None
        jumps = self.jump_matrix.get((source, destination))
        return None if jumps is None else jumps * self.constraints.travel.seconds_per_jump

    def restrict_contracts(self, selected_contract_ids: tuple[int, ...]) -> RouteProblem:
        """Keep only one optional contract set while preserving every mandatory route constraint.

        Optional courier feasibility is downward-closed. Removing optional pickup/delivery pairs can
        only remove service time, cargo, collateral, and parcel load. The jump matrix is a metric
        closure, so shortcutting deleted actions never lengthens travel. Mandatory waypoints, active
        shipments and the required finish remain in the problem. Therefore, if a reduced set C is
        infeasible, every full-universe selection containing C is infeasible too.
        """

        selected_contract_id_set = frozenset(selected_contract_ids)
        known_contract_ids = {contract.contract_id for contract in self.contracts}
        unknown_contract_ids = tuple(sorted(selected_contract_id_set - known_contract_ids))
        if unknown_contract_ids:
            raise ValueError(
                f"reduced exact selection contains unknown contract IDs: {unknown_contract_ids}"
            )
        selected_contracts = tuple(
            contract
            for contract in self.contracts
            if contract.contract_id in selected_contract_id_set
        )
        selected_contract_scores = tuple(
            score for score in self.scores if score.contract.contract_id in selected_contract_id_set
        )
        return replace(
            self,
            contracts=selected_contracts,
            scores=selected_contract_scores,
        )


def _endpoints(jobs: tuple[RoutableContract, ...]) -> set[int]:
    return {system for job in jobs for system in (job.origin_system_id, job.destination_system_id)}
