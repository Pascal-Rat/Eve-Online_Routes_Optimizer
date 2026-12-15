"""Durable local planning session: snapshots, proposed routes, and live obligations."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, overload
from uuid import uuid4

from eve_courier_optimizer.application.courier_trip import CourierTrip
from eve_courier_optimizer.application.file_lock import WorkspaceConflict
from eve_courier_optimizer.application.plan_contract import PlanPayload
from eve_courier_optimizer.application.plan_file import solve_result_to_dict
from eve_courier_optimizer.application.planner import CourierPlanner, RoutePlan
from eve_courier_optimizer.domain import (
    CollateralMode,
    ContractSnapshot,
    parse_esi_datetime,
)
from eve_courier_optimizer.eve.esi import EsiClient, utc_now
from eve_courier_optimizer.eve.zkill import ZkillClient
from eve_courier_optimizer.routing.candidates import CandidatePool
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.web import requests, responses
from eve_courier_optimizer.web.contracts import (
    ExecutionResponse,
    OperationResponse,
    PlanResponse,
    RankResponse,
    ScanResponse,
    StatusResponse,
    Suggestions,
    TransitionIdentity,
)
from eve_courier_optimizer.web.operations import (
    Operation,
    OperationResult,
    ScanObservation,
    compute_operation,
)
from eve_courier_optimizer.web.workspace_store import WorkspaceStore
from eve_courier_optimizer.web.workspace_view import WorkspaceView


def default_workspace_path() -> Path:
    """Return the durable, credential-free working directory used by the local UI."""

    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "EveCourierRouteOptimizer"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "EveCourierRouteOptimizer"
    xdg_data_home = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data_home) if xdg_data_home else Path.home() / ".local" / "share"
    return base / "eve-courier-route-optimizer"


@dataclass(frozen=True, slots=True)
class _Proposal:
    id: str
    plan: RoutePlan
    snapshot: ContractSnapshot
    payload: PlanPayload


class PlanningWorkspace:
    """The local UI's saved snapshot, proposed plan, and active courier trip."""

    def __init__(
        self,
        graph: UniverseGraph,
        esi: EsiClient,
        workspace: Path,
        zkill: ZkillClient | None = None,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.graph = graph
        self.esi = esi
        self.planner = CourierPlanner(graph, esi, zkill, clock=clock)
        self.clock = clock
        self.workspace = workspace.resolve()
        self.store = WorkspaceStore(self.workspace)
        self._state = self.store.load()
        self._proposal: _Proposal | None = None
        self._view = WorkspaceView(self.graph, self._state.observation, self.trip, self._state.plan)

    @property
    def zkill(self) -> ZkillClient | None:
        return self.planner.zkill

    @property
    def revision(self) -> int:
        return self._state.revision

    @property
    def observation(self) -> ContractSnapshot | None:
        """Acquisition metadata remains available across an SDE upgrade for a safe refresh."""
        return self._proposal.snapshot if self._proposal else self._state.observation

    @property
    def snapshot(self) -> ContractSnapshot | None:
        return self._view.snapshot

    @property
    def trip(self) -> CourierTrip | None:
        return self._state.trip

    @property
    def plan(self) -> RoutePlan | None:
        return self._proposal.plan if self._proposal is not None else None

    @property
    def proposal_id(self) -> str | None:
        return self._proposal.id if self._proposal is not None else None

    @property
    def plan_payload(self) -> PlanPayload | None:
        return self._view.plan_payload

    def _commit(
        self,
        *,
        observation: ContractSnapshot | None,
        trip: CourierTrip | None,
        raw_plan: PlanPayload | None,
    ) -> None:
        # Prepare the display before the single durable write. On failure keep the old view.
        view = WorkspaceView(self.graph, observation, trip, raw_plan)
        self._state = self.store.commit(
            expected_revision=self.revision, observation=observation, trip=trip, plan=raw_plan
        )
        self._proposal = None
        self._view = view

    def _publish_proposal(self, plan: RoutePlan, snapshot: ContractSnapshot) -> PlanResponse:
        payload = solve_result_to_dict(plan.result, plan.problem)
        proposal = _Proposal(uuid4().hex, plan, snapshot, payload)
        view = WorkspaceView(self.graph, snapshot, self.trip, payload)
        # A replan is session-only. Bump the revision but keep the applied trip
        # and its original listings together until the pilot accepts the proposal.
        self._state = self.store.commit(
            expected_revision=self.revision,
            observation=self._state.observation if self.trip else snapshot,
            trip=self.trip,
            plan=self._state.plan if self.trip else payload,
        )
        self._proposal = proposal
        self._view = view
        return view.proposal(self._transition_identity(), self.clock())

    def _transition_identity(self) -> TransitionIdentity:
        return {"revision": self.revision, "proposal_id": self.proposal_id}

    def require_revision(self, body: dict[str, object], *, required: bool = False) -> None:
        expected = body.get("expected_revision")
        if (required or expected is not None) and (
            type(expected) is not int or expected != self.revision
        ):
            raise WorkspaceConflict("the workspace changed; reload and review the current proposal")

    def publish(self, result: OperationResult, *, expected_revision: int) -> OperationResponse:
        if expected_revision != self.revision:
            raise WorkspaceConflict(
                "the workspace changed while this operation ran; reload and retry"
            )
        if isinstance(result, CandidatePool):
            return {
                **responses.ranked_contracts(result, self.graph),
                **self._transition_identity(),
            }
        if isinstance(result, ScanObservation):
            if self.trip is not None:
                raise ValueError("an execution session already exists; use Replan")
            self._commit(observation=result.snapshot, trip=self.trip, raw_plan=None)
            return {
                "snapshot": responses.snapshot_summary(self.snapshot, self.graph),
                **self._transition_identity(),
            }
        return self._publish_proposal(result.plan, result.snapshot)

    @overload
    def _operate(
        self, operation: Literal[Operation.SCAN], body: dict[str, object]
    ) -> ScanResponse: ...

    @overload
    def _operate(
        self, operation: Literal[Operation.RANK], body: dict[str, object]
    ) -> RankResponse: ...

    @overload
    def _operate(
        self, operation: Literal[Operation.SOLVE], body: dict[str, object]
    ) -> PlanResponse: ...

    @overload
    def _operate(
        self, operation: Literal[Operation.REPLAN], body: dict[str, object]
    ) -> PlanResponse: ...

    def _operate(self, operation: Operation, body: dict[str, object]) -> OperationResponse:
        self.require_revision(body)
        revision = self.revision
        result = compute_operation(
            operation,
            self.planner,
            body,
            observation=self.observation,
            trip=self.trip,
            at=self.clock(),
        )
        return self.publish(result, expected_revision=revision)

    def artifact(self, filename: str) -> object | None:
        return self._view.artifact(filename)

    def status(self) -> StatusResponse:
        latest = self.store.load()
        if latest.revision != self.revision:
            self._view = WorkspaceView(self.graph, latest.observation, latest.trip, latest.plan)
            self._state = latest
            self._proposal = None
        return self._view.status(
            self._transition_identity(),
            self.clock(),
            warnings=self._state.warnings,
            can_apply=self.plan is not None and self.plan.result.certificate.feasibility_verified,
        )

    def region_matches(self, query: str) -> Suggestions:
        return self._view.region_matches(query)

    def system_matches(self, query: str) -> Suggestions:
        return self._view.system_matches(query)

    def scan(self, body: dict[str, object]) -> ScanResponse:
        return self._operate(Operation.SCAN, body)

    def rank(self, body: dict[str, object]) -> RankResponse:
        return self._operate(Operation.RANK, body)

    def solve(self, body: dict[str, object]) -> PlanResponse:
        return self._operate(Operation.SOLVE, body)

    def start_execution(self, body: dict[str, object]) -> ExecutionResponse:
        self.require_revision(body, required=True)
        proposal = self._proposal
        if proposal is None or body.get("proposal_id") != proposal.id:
            raise WorkspaceConflict(
                "this proposal is no longer current; reload and review before applying it"
            )
        plan = proposal.plan
        constraints = plan.problem.constraints
        if (
            constraints.collateral_mode is CollateralMode.LOCKED
            and plan.result.selected_contract_ids
            and body.get("confirm_locked_acceptance") is not True
        ):
            raise ValueError(
                "locked mode requires confirmation that every selected contract was accepted in EVE"
            )
        state = self.planner.apply_plan(
            plan,
            at=max(self.clock(), constraints.snapshot_time),
            previous=self.trip,
        )
        self._commit(observation=proposal.snapshot, trip=state, raw_plan=proposal.payload)
        return self._view.execution(self._transition_identity(), self.clock())

    def record_action(self, body: dict[str, object]) -> ExecutionResponse:
        self.require_revision(body)
        if self.trip is None:
            raise ValueError("start an execution session before recording an action")
        action = str(body.get("action", ""))
        raw_at = str(body.get("at", "now"))
        at = self.clock() if raw_at.casefold() == "now" else parse_esi_datetime(raw_at)
        if action == "route_system":
            try:
                system_id = int(str(body.get("system_id", "")))
            except ValueError as error:
                raise ValueError("system_id must be an integer") from error
            state = self.trip.reach_system(system_id, at)
        elif action in {"pickup", "delivery"}:
            try:
                contract_id = int(str(body.get("contract_id", "")))
            except ValueError as error:
                raise ValueError("contract_id must be an integer") from error
            if action == "pickup":
                state = self.trip.pick_up(
                    self.snapshot,
                    self.graph,
                    contract_id,
                    at,
                    reviewing_plan=self._proposal is not None,
                )
            else:
                state = self.trip.deliver(contract_id, at)
        else:
            raise ValueError("action must be 'pickup', 'delivery', or 'route_system'")
        self._commit(observation=self._state.observation, trip=state, raw_plan=self._state.plan)
        return self._view.execution(self._transition_identity(), self.clock())

    def replan(self, body: dict[str, object]) -> PlanResponse:
        return self._operate(Operation.REPLAN, body)

    def reset_execution(self, body: dict[str, object] | None = None) -> ExecutionResponse:
        self.require_revision(body or {})
        self._commit(observation=self.observation, trip=None, raw_plan=None)
        return self._view.execution(self._transition_identity(), self.clock())

    def extend_horizon(self, body: dict[str, object]) -> ExecutionResponse:
        self.require_revision(body)
        if self.trip is None:
            raise ValueError("start an execution session before extending its horizon")
        minutes = requests.FormFields(body).optional_integer("minutes", minimum=1)
        if minutes is None:
            raise ValueError("minutes is required")
        state = self.trip.extend_horizon(
            additional_seconds=minutes * 60, at=max(self.clock(), self.trip.current_time)
        )
        self._commit(observation=self.observation, trip=state, raw_plan=None)
        return self._view.execution(self._transition_identity(), self.clock())
