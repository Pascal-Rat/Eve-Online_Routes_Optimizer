# How the solver finds and proves a route

The planner chooses which contracts to take and when to pick up and deliver each parcel.
It maximizes **total gross reward**. Expenses, market changes and risk are outside that calculation.
The [domain guide](DOMAIN.md) explains the snapshot, travel rules and collateral modes.

## A small example you can check yourself

Your ship starts at the pickup station. You have ten minutes, just enough for one flight to
the delivery station. Assume zero service time, ample collateral and no other restrictions.

| Contract | Cargo | Reward |
| --- | ---: | ---: |
| A | 6 m³ | 9M ISK |
| B | 5 m³ | 8M ISK |
| C | 5 m³ | 8M ISK |

With a 10 m³ hold, A has the highest individual reward. Choosing it leaves 4 m³ and rules out
both other jobs. Choosing B and C fills the hold and earns **16M ISK**. Every route either
includes A and earns at most 9M, or skips A and earns at most 16M. That proves the 16M route
is optimal.

## How the planner scales up

**Find a route.** Start with accepted work and required systems. For each optional parcel,
look for a cheap place to insert its pickup and a later delivery. A pickup can fit at departure
and still overload the ship halfway through the trip. The planner tracks capacity along every
leg. An independent simulation checks every route before the planner can recommend it.

**Find a ceiling.** Suppose a route through three stations could earn 22M if the ship could
ignore pickup order. That gives the real route a ceiling of 22M. The planner tries to fit
those jobs into a valid trip, moving some jobs or trying different ones when necessary.
A failed attempt leaves the ceiling intact. The full solver can then search individual events.

**Skip work when possible.** A single haul lane can be solved by packing each trip. Some
return trips with locked collateral can instead be solved by testing contract combinations
in reward order. Either shortcut can finish the proof before the larger models are built.

## When the proof is finished

| Result | How to use it |
| --- | --- |
| Proven optimal | Route reward equals the ceiling. Check whether a candidate cap narrowed the scope. |
| Feasible, proof open | You have a verified route. With 20M earned and a 22M ceiling, at most 2M remains to find. |
| Proven infeasible | Even the mandatory requirements cannot all be met. Check deadlines, capacity and required travel. |
| Unknown | Search ended without a verified route or a proof of infeasibility. A longer search may help. |

A zero-reward trip can be feasible. For example, the ship may have to visit a waypoint even if
no contract fits. A reward proof also leaves open whether a quicker route can earn the same amount.

For the model equations, limits and implementation, see [Optimization and proof](OPTIMIZATION.md).
