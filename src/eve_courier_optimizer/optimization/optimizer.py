"""One verified route, one decreasing reward ceiling and one shared deadline."""

from __future__ import annotations

import time
from collections.abc import Callable

from eve_courier_optimizer.domain import CollateralMode, SolveResult
from eve_courier_optimizer.optimization.proof_certificate import SearchEvidence, certify
from eve_courier_optimizer.optimization.search import SearchResult, SearchStep
from eve_courier_optimizer.optimization.search.native import NativeSearch
from eve_courier_optimizer.optimization.solver_config import SearchBudget, SolverConfig
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.exhaustive_optimum import solve_exhaustively
from eve_courier_optimizer.verification.route_replay import VerifiedRoute


class RouteOptimizer:
    def __init__(
        self,
        problem: RouteProblem,
        graph: UniverseGraph,
        *,
        config: SolverConfig | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.problem = problem
        self.graph = graph
        self.config = config or SolverConfig()
        self.progress = progress
        self.steps: list[SearchStep] = []
        self._last_step = 0.0

    def _record(
        self, phase: str, search: SearchEvidence, states: int = 0, exclusions: int = 0
    ) -> None:
        now = time.perf_counter()
        reward = search.incumbent.quality[0] if search.incumbent else None
        self.steps.append(
            SearchStep(
                phase, now - self._last_step, reward, search.upper_bound_units, states, exclusions
            )
        )
        self._last_step = now

    def solve(self) -> SolveResult:
        self.steps.clear()
        started = self._last_step = time.perf_counter()
        budget = SearchBudget(self.config.max_time_seconds)
        if self.progress:
            self.progress("Building a feasible route")
        p = self.problem
        if p.impossible_start:
            return certify(
                p, SearchEvidence(None, None, "NATIVE_INFEASIBLE", proven_infeasible=True)
            )
        native = NativeSearch.prepare(p, self.graph)
        seed = native.construct(deadline=budget.deadline)
        total = p.committed_reward_units + sum(j.reward_units for j in p.contracts)
        search = SearchEvidence(seed, total, "TIME_LIMIT")
        self._record("construct", search)
        if search.reward_proven:
            search.solver_status = "TRIVIAL_BOUND_MATCHED"
        elif not budget.expired():
            before = time.perf_counter()
            self._native_search(search, budget, native)
            search.compact_seconds = time.perf_counter() - before
            if not search.finished and not budget.expired() and self.config.relaxation_time_seconds:
                self._bound_and_repair(search, budget, native)

        if search.reward_proven and not budget.expired():
            if self.config.minimize_finish_time_after_proof:
                assert search.incumbent is not None
                if self.progress:
                    self.progress("Reward proven. Checking for a shorter route")
                shorter, _ = native.shorten(
                    search.incumbent, budget.remaining(self.config.secondary_time_seconds)
                )
                search.consider(shorter)
                self._record("shorten", search)
            self._check_reference(search, budget)
        search.wall_time_seconds = time.perf_counter() - started
        return certify(p, search)

    def _native_search(
        self, search: SearchEvidence, budget: SearchBudget, native: NativeSearch
    ) -> None:
        # A single lane is a packing problem. Otherwise use the wallet ceiling
        # and a verified starting route to prune the general exact search.
        batches = native.batches(search.incumbent, budget.remaining())
        if batches is not None:
            self._accept(search, batches, "NATIVE_BATCH")
            self._record("single_lane", search, batches.explored_states)
            return

        wallet = native.collateral_bound(budget.remaining())
        if wallet is not None:
            search.tighten(wallet[0])
            self._record("wallet", search)
        proposal = wallet[1] if wallet else ()
        if search.incumbent and not search.reward_proven and not budget.expired():
            # More jobs than ports guarantees shared pickups. Otherwise only
            # spend time on repair when the wallet suggests a specific mix.
            jobs = len(search.incumbent.selected_contract_ids)
            if proposal or jobs > len(self.problem.endpoint_system_ids):
                self._repair(search, native, proposal, budget.improvement_deadline())
        if search.reward_proven:
            search.solver_status = (
                "NATIVE_COLLATERAL_OPTIMAL" if wallet else "TRIVIAL_BOUND_MATCHED"
            )
            return
        if not budget.expired():
            seconds = budget.proof_seconds(self.config.relaxation_time_seconds)
            result = native.exact(search.incumbent, seconds)
            self._accept(search, result)
            self._record("exact", search, result.explored_states, native.exclusion_count)

    def _repair(
        self,
        search: SearchEvidence,
        native: NativeSearch,
        proposal: tuple[int, ...],
        deadline: float,
    ) -> None:
        assert search.upper_bound_units is not None
        candidate = native.repair(
            search.incumbent,
            proposal,
            ceiling=search.upper_bound_units,
            seed=self.config.random_seed,
            deadline=deadline,
        )
        if candidate:
            search.consider(candidate)
        self._record("repair", search)

    def _accept(self, search: SearchEvidence, result: SearchResult, method: str = "NATIVE") -> None:
        if result.complete and result.upper_bound_units is None:
            search.proven_infeasible = True
            search.upper_bound_units = None
            search.solver_status = method + "_INFEASIBLE"
            return
        if result.objective_units is not None:
            witness = VerifiedRoute.verify(
                self.problem, self.graph, result.visits, result.selected_contract_ids
            )
            if witness.quality[0] != result.objective_units:
                raise RuntimeError("native search disagrees with route replay")
            search.consider(witness)
        search.tighten(result.upper_bound_units)
        if search.reward_proven:
            search.solver_status = method + "_OPTIMAL"
        else:
            search.solver_status = "NATIVE_LIMIT"

    def _bound_and_repair(
        self, search: SearchEvidence, budget: SearchBudget, native: NativeSearch
    ) -> None:
        if self.progress:
            self.progress("Bounding reward and trying the proposed contracts")
        result = native.system_bound(
            search.incumbent,
            deadline=budget.deadline,
            limit=self.config.relaxation_time_seconds,
            seed=self.config.random_seed,
            workers=self.config.num_workers,
            log=self.config.log_search_progress,
        )
        search.master = result
        if result.status_name == "INFEASIBLE":
            search.proven_infeasible = True
            search.upper_bound_units = None
            search.solver_status = "MASTER_INFEASIBLE"
        else:
            search.tighten(result.upper_bound_units)
        self._record("system_bound", search)
        if search.proven_infeasible:
            return
        if (
            result.proposal
            and search.incumbent
            and not search.reward_proven
            and not budget.expired()
        ):
            proposal = tuple(native.contracts[i] for i in result.proposal)
            self._repair(search, native, proposal, budget.deadline)
        search.solver_status = "MASTER_BOUND_MATCHED" if search.reward_proven else "MASTER_BOUND"

    def _check_reference(self, result: SearchEvidence, budget: SearchBudget) -> None:
        if (
            result.reward_proven
            and self.problem.constraints.collateral_mode is CollateralMode.LOCKED
            and not self.problem.active_shipments
            and not self.problem.constraints.required_system_ids
            and len(self.problem.contracts) <= self.config.independent_reference_limit
            and not budget.expired()
        ):
            reference = solve_exhaustively(
                self.problem,
                contract_limit=self.config.independent_reference_limit,
                deadline=budget.deadline,
            )
            if reference.complete and reference.objective_units != result.upper_bound_units:
                raise RuntimeError(
                    "Reward optimum disagrees with independent exhaustive reference solver: "
                    f"{result.upper_bound_units} != {reference.objective_units}"
                )
            result.reference_verified = reference.complete
            self._record("reference", result)
