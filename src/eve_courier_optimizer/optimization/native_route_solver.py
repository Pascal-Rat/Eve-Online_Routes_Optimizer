"""Run bounded route searches and independently verify native witnesses."""

from __future__ import annotations

import math
import os
import time
from concurrent.futures import ThreadPoolExecutor

from eve_courier_optimizer._native import ExactStrategy
from eve_courier_optimizer._native import RewardSearchResult as NativeSearchResult
from eve_courier_optimizer.optimization.native_problem import NativeProblem
from eve_courier_optimizer.optimization.search_evidence import (
    CollateralBound,
    NativeOutcome,
    RewardSearchResult,
    SearchMethod,
    TripFlowResult,
    TripFlowStatus,
)
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import VerifiedRoute

MAX_SEARCH_SECONDS = 86_400.0


def _remaining_seconds(deadline: float) -> float:
    return min(MAX_SEARCH_SECONDS, max(0.0, deadline - time.perf_counter()))


class NativeRouteSolver:
    """Run native algorithms for a single problem. Replay any returned route."""

    def __init__(self, problem: RouteProblem, graph: UniverseGraph) -> None:
        self.problem = problem
        self.graph = graph
        self.native = NativeProblem(problem)
        self._infeasible_selections: list[list[int]] = []
        self.trip_flow_skip_reason = self.native.indexed.trip_flow_skip_reason

    def _verify(self, route: list[int]) -> VerifiedRoute:
        return VerifiedRoute.verify(self.problem, self.graph, *self.native.decode_route(route))

    def build_initial_route(self, *, deadline: float = math.inf) -> VerifiedRoute | None:
        route = self.native.indexed.build_initial_route(
            self.native.ranked_tasks(), _remaining_seconds(deadline)
        )
        return self._verify(route) if route is not None else None

    def compute_collateral_bound(self, seconds: float) -> CollateralBound | None:
        result = self.native.indexed.compute_collateral_bound(min(MAX_SEARCH_SECONDS, seconds))
        if result is None:
            return None
        return CollateralBound(
            self.problem,
            result.upper_bound,
            self.native.contract_ids_for_tasks(result.proposed_tasks),
        )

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
    ) -> TripFlowResult:
        from eve_courier_optimizer._bounds import compute_trip_flow_bound

        visits = self.native.encode_route(incumbent) if incumbent else None
        seconds = min(limit, _remaining_seconds(deadline))
        result = compute_trip_flow_bound(
            self.native.indexed,
            visits,
            seconds,
            seed & 0x7FFFFFFF,
            workers,
            log,
            self._infeasible_selections,
        )

        return TripFlowResult(
            problem=self.problem,
            status=TripFlowStatus(result.status_name),
            upper_bound_units=result.upper_bound_units,
            proposed_contract_ids=self.native.contract_ids_for_tasks(result.proposed_task_indices),
            wall_time_seconds=result.wall_time_seconds,
            branches=result.branches,
            conflicts=result.conflicts,
            routed_systems=result.routed_systems,
            pairs=result.pairs,
            cliques=result.cliques,
        )

    def _reward_floor(self, incumbent: VerifiedRoute | None) -> int:
        if incumbent is None:
            return -1
        incumbent.require_problem(self.problem)
        return incumbent.reward_units

    def solve_single_lane(
        self, incumbent: VerifiedRoute | None, seconds: float
    ) -> RewardSearchResult | None:
        result = self.native.indexed.solve_single_lane(
            self._reward_floor(incumbent), min(MAX_SEARCH_SECONDS, seconds)
        )
        if result is None:
            return None
        return self._decode_search_result(result, SearchMethod.SINGLE_LANE_PACKING, "single lane")

    def maximize_reward(
        self, incumbent: VerifiedRoute | None, seconds: float, workers: int = 1
    ) -> RewardSearchResult:
        result = self.native.indexed.maximize_reward(
            self._reward_floor(incumbent), min(MAX_SEARCH_SECONDS, seconds), workers
        )
        self._infeasible_selections = result.infeasible_selections
        detail = (
            "system visits"
            if result.strategy == ExactStrategy.SYSTEM_VISITS
            else f"contract selection ({result.fallback_reason})"
        )
        return self._decode_search_result(result.search, SearchMethod.EXACT, detail)

    def _decode_search_result(
        self,
        result: NativeSearchResult,
        method: SearchMethod,
        strategy: str,
    ) -> RewardSearchResult:
        route = result.route
        candidate = self._verify(route) if route is not None else None
        if candidate and candidate.reward_units != result.reward:
            raise RuntimeError("native search disagrees with route replay")
        # A negative native reward means no witness was found. Only exhaustion
        # of all choices can convert that observation into infeasibility.
        if not result.complete:
            outcome = NativeOutcome.INTERRUPTED
        elif result.reward < 0:
            outcome = NativeOutcome.INFEASIBLE
        else:
            outcome = NativeOutcome.OPTIMAL
        return RewardSearchResult(
            outcome=outcome,
            problem=self.problem,
            method=method,
            candidate=candidate,
            upper_bound_units=result.reward if outcome is NativeOutcome.OPTIMAL else None,
            explored_states=result.explored_states,
            strategy=strategy,
        )

    def minimize_manifest_jumps(
        self, incumbent: VerifiedRoute, seconds: float
    ) -> tuple[VerifiedRoute, bool]:
        """Minimize jumps for a fixed manifest without changing its reward proof."""
        incumbent.require_problem(self.problem)
        selected = sorted(self.native.tasks_for_contracts(incumbent.selected_contract_ids))
        jumps = sum(len(leg.jump_path) - 1 for leg in incumbent.simulation.travel_legs)
        result = self.native.indexed.minimize_manifest_jumps(
            selected, jumps, min(MAX_SEARCH_SECONDS, seconds)
        )
        route = result.route
        if route is None:
            return incumbent, result.complete
        shorter = self._verify(route)
        if set(shorter.selected_contract_ids) != set(incumbent.selected_contract_ids):
            raise RuntimeError("duration refinement changed the selected contracts")
        return shorter, result.complete

    def improve_route(
        self,
        incumbent: VerifiedRoute | None,
        proposal: tuple[int, ...],
        *,
        ceiling: int,
        seed: int,
        deadline: float,
        workers: int = 1,
        starting_route: VerifiedRoute | None = None,
    ) -> VerifiedRoute | None:
        if not incumbent:
            return None
        route = self.native.encode_route(incumbent)
        if route is None or time.perf_counter() >= deadline:
            return incumbent
        preferred = self.native.tasks_for_contracts(proposal)

        def repair(attempt: tuple[list[int], int]) -> list[int] | None:
            visits, random_seed = attempt
            seconds = _remaining_seconds(deadline)
            if seconds <= 0:
                return None
            return self.native.indexed.improve_route(
                visits, preferred, min(ceiling, 1 << 62), random_seed & 0xFFFFFFFF, seconds
            )

        # A higher-paying starting route can lead repair to a worse local
        # optimum. Give one worker the pre-search route when it differs.
        count = min(workers, os.cpu_count() or 1) if workers > 1 else 1
        if count == 1:
            answers = [repair((route, seed))]
        else:
            starts = [(route, seed + offset) for offset in range(count)]
            if starting_route is not None and starting_route is not incumbent:
                original = self.native.encode_route(starting_route)
                if original is not None and original != route:
                    starts[-1] = (original, seed)
            # Native calls release the GIL and only read the indexed problem.
            # Replay on the calling thread since the graph caches paths.
            with ThreadPoolExecutor(max_workers=count) as pool:
                answers = list(pool.map(repair, starts))

        best = incumbent
        for answer in answers:
            if answer is not None and answer != route:
                improved = self._verify(answer)
                if improved.quality > best.quality:
                    best = improved
        return best
