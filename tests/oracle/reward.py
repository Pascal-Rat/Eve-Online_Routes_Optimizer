"""Count every accepted reward once and retain safe integer ceilings from CP-SAT."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ortools.sat.python import cp_model

from eve_courier_optimizer.routing.route_problem import RouteProblem


def reward_variable(
    model: cp_model.CpModel,
    problem: RouteProblem,
    selected: dict[int, cp_model.IntVar],
    *,
    name: str,
) -> cp_model.IntVar:
    committed = problem.committed_reward_units
    maximum = committed + sum(job.reward_units for job in problem.contracts)
    reward = model.new_int_var(committed, maximum, name)
    model.add(
        reward
        == committed
        + sum(job.reward_units * selected[job.contract_id] for job in problem.contracts)
    )
    return reward


def integer_upper_bound(raw_bound: float) -> int:
    """Conservatively convert CP-SAT's double objective bound to an integer ceiling."""

    if abs(raw_bound) <= 2**53 - 1:
        return int(math.ceil(raw_bound))
    return int(math.ceil(math.nextafter(raw_bound, math.inf)))


@dataclass(slots=True)
class RewardBoundRecorder:
    """Retain explicit CP-SAT bound events for one integer reward maximization.

    An UNKNOWN response can contain a default zero if stopped before search initialization.
    Only an actual bound callback certifies progress in that case. OR-Tools serializes these
    callbacks under its response-manager mutex. Use a fresh recorder for each reward solve.
    Duration minimization uses a different objective.
    """

    upper_bound_units: int | None = None

    def __call__(self, raw_bound: float) -> None:
        if not math.isfinite(raw_bound):
            return
        bound = integer_upper_bound(raw_bound)
        if self.upper_bound_units is None or bound < self.upper_bound_units:
            self.upper_bound_units = bound
