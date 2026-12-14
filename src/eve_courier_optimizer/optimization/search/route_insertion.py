"""Choose the insertion implementation once per problem, reusing its travel table."""

import math

from eve_courier_optimizer.optimization.search.native import NativeSearch
from eve_courier_optimizer.optimization.search.portable import PortableBuilder
from eve_courier_optimizer.routing.route_problem import RouteProblem
from eve_courier_optimizer.routing.universe import UniverseGraph
from eve_courier_optimizer.verification.route_replay import VerifiedRoute


class RouteBuilder:
    def __init__(self, problem: RouteProblem, graph: UniverseGraph) -> None:
        self.native = NativeSearch.prepare(problem, graph)
        self.builder = self.native or PortableBuilder(problem, graph)

    def construct(self, *, deadline: float = math.inf) -> VerifiedRoute | None:
        return self.builder.construct(deadline=deadline)

    def repair(
        self,
        incumbent: VerifiedRoute | None,
        proposal: tuple[int, ...],
        *,
        ceiling: int,
        seed: int,
        deadline: float,
    ) -> VerifiedRoute | None:
        return self.builder.repair(
            incumbent, proposal, ceiling=ceiling, seed=seed, deadline=deadline
        )
