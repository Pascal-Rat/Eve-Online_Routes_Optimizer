"""Read-only projection of the visible plan, trip and universe for the local UI."""

from copy import deepcopy
from datetime import datetime

from eve_courier_optimizer import __version__
from eve_courier_optimizer.application.courier_trip import CourierTrip
from eve_courier_optimizer.application.plan_contract import PlanPayload
from eve_courier_optimizer.application.trip_file import trip_to_dict
from eve_courier_optimizer.domain import ContractSnapshot
from eve_courier_optimizer.eve.snapshot_file import snapshot_to_dict
from eve_courier_optimizer.routing.candidates import CandidatePool
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.web import responses
from eve_courier_optimizer.web.contracts import (
    ExecutionResponse,
    PlanResponse,
    RankResponse,
    ScanResponse,
    StatusResponse,
    Suggestion,
    Suggestions,
    TransitionIdentity,
)


class WorkspaceView:
    def __init__(
        self,
        graph: UniverseGraph,
        observation: ContractSnapshot | None,
        trip: CourierTrip | None,
        raw: PlanPayload | None,
    ) -> None:
        self.graph = graph
        self.observation = observation
        self.trip = trip
        self._raw = raw
        self._decorated = self._decorate()

    @property
    def snapshot(self) -> ContractSnapshot | None:
        observation = self.observation
        return (
            observation
            if observation is not None
            and observation.sde_build_number == self.graph.metadata.build_number
            else None
        )

    @property
    def displayed_plan(self) -> PlanPayload | None:
        return deepcopy(self._decorated)

    def _decorate(self) -> PlanPayload | None:
        observation = self.snapshot
        raw = self._raw
        if raw is None or observation is None:
            return None
        scope = raw["scope"]
        if (
            scope.get("snapshot_fetched_at") != observation.fetched_at.isoformat()
            or scope.get("sde_build_number") != self.graph.metadata.build_number
        ):
            return None
        return responses.decorate_plan(deepcopy(raw), self.graph, observation, self.trip)

    def artifact(self, filename: str) -> object | None:
        if filename == "snapshot.json" and self.observation is not None:
            return snapshot_to_dict(self.observation)
        if filename == "plan.json":
            return deepcopy(self._raw)
        if filename == "execution.json" and self.trip is not None:
            return trip_to_dict(self.trip)
        return None

    def ranking(self, pool: CandidatePool, identity: TransitionIdentity) -> RankResponse:
        return {**responses.ranked_contracts(pool, self.graph), **identity}

    def scan(self, identity: TransitionIdentity) -> ScanResponse:
        return {"snapshot": responses.snapshot_summary(self.snapshot, self.graph), **identity}

    def execution(self, identity: TransitionIdentity, now: datetime) -> ExecutionResponse:
        return {
            "execution": responses.trip_response(self.trip, self.graph, now),
            "plan": self.displayed_plan,
            **identity,
        }

    def proposal(self, identity: TransitionIdentity, now: datetime) -> PlanResponse:
        displayed = self.displayed_plan
        assert displayed is not None
        return {
            "snapshot": responses.snapshot_summary(self.snapshot, self.graph),
            "plan": displayed,
            "execution": responses.trip_response(self.trip, self.graph, now),
            **identity,
        }

    def status(
        self,
        identity: TransitionIdentity,
        now: datetime,
        *,
        warnings: tuple[str, ...],
        can_apply: bool,
    ) -> StatusResponse:
        return {
            "app_version": __version__,
            **identity,
            "warnings": list(warnings),
            "snapshot_requires_refresh": self.observation is not None and self.snapshot is None,
            "sde": {
                "build_number": self.graph.metadata.build_number,
                "release_date": self.graph.metadata.release_date,
                "systems": len(self.graph.systems),
                "regions": len(self.graph.regions),
                "empire_regions": len(self.graph.empire_region_ids()),
                "npc_stations": len(self.graph.station_systems),
            },
            "snapshot": responses.snapshot_summary(self.snapshot, self.graph),
            "plan": self.displayed_plan,
            "execution": responses.trip_response(self.trip, self.graph, now),
            "plan_armable": can_apply,
            "artifacts": {
                "snapshot": self.observation is not None,
                "plan": self._raw is not None,
                "execution": self.trip is not None,
            },
        }

    def region_matches(self, query: str) -> Suggestions:
        needle = query.casefold().strip()
        matches: list[Suggestion] = [
            Suggestion(id=region.region_id, name=region.name)
            for region in sorted(self.graph.regions.values(), key=lambda item: item.name)
            if not needle or needle in region.name.casefold()
        ][:50]
        return {"items": matches}

    def system_matches(self, query: str) -> Suggestions:
        needle = query.casefold().strip()
        if len(needle) < 2:
            return {"items": []}
        matches: list[Suggestion] = [
            Suggestion(
                id=system.system_id,
                name=system.name,
                security_status=system.security_status,
            )
            for system in sorted(self.graph.systems.values(), key=lambda item: item.name)
            if needle in system.name.casefold()
        ][:30]
        return {"items": matches}
