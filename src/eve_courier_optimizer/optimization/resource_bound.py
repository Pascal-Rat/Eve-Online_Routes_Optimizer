"""Optimistic reward limits for trips that outlast the exact search."""

from fractions import Fraction

from eve_courier_optimizer.domain import CollateralMode
from eve_courier_optimizer.routing.route_problem import RouteProblem


def _fractional_reward(costs: list[tuple[int, int]], budget: int) -> int:
    """Allow a fraction of the last parcel. Exact ratios keep large ISK amounts safe."""
    reward = 0
    for cost, value in sorted(costs, key=lambda item: Fraction(item[0], item[1])):
        if cost > budget:
            # Even the best integer route cannot exceed the fractional optimum.
            return reward + budget * value // cost
        budget -= cost
        reward += value
    return reward


def resource_ceiling(problem: RouteProblem) -> int:
    """Relax the route to a fractional knapsack over cargo time and collateral."""
    limits = problem.constraints
    travel = limits.travel
    hold = limits.cargo_capacity_units
    wallet = limits.collateral_budget_units
    rolling = limits.collateral_mode is CollateralMode.ROLLING
    seconds = max(
        0, limits.horizon_seconds - problem.mandatory_action_count * travel.service_seconds
    )
    cargo_budget = hold * seconds
    funds = wallet * seconds if rolling else wallet - problem.initial_collateral_units
    costs: list[tuple[int, int, int]] = []
    for job in problem.contracts:
        if not job.reward_units:
            continue
        jumps = problem.jump_matrix[job.origin_system_id, job.destination_system_id]
        flight = jumps * travel.seconds_per_jump
        # A parcel occupies space for at least its direct flight. During each
        # service stop the ship cannot travel, so charge the whole hold.
        service = 2 * travel.service_seconds
        cargo = job.volume_units * flight + hold * service
        collateral = job.collateral_units
        if rolling:
            collateral = collateral * flight + wallet * service
        costs.append((cargo, collateral, job.reward_units))

    # Any nonnegative sum of the two constraints still contains every feasible
    # manifest. Cross-multiply to price equal shares of the budgets exactly.
    prices = [(1, 0), (0, 1)]
    if cargo_budget and funds:
        prices.extend([(funds, cargo_budget), (3 * funds, cargo_budget), (funds, 3 * cargo_budget)])
    return problem.committed_reward_units + min(
        _fractional_reward(
            [(a * cargo + b * money, reward) for cargo, money, reward in costs],
            a * cargo_budget + b * funds,
        )
        for a, b in prices
    )
