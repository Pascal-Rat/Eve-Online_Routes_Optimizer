# How the solver works

The solver chooses **which jobs to take and in what order to fly them**. It maximizes gross
reward within your time budget. ISK per hour is for comparison. Costs and losses are excluded.

Suppose you have a 10 m³ hold and time for one trip between two stations.

| Job | Cargo | Reward |
| --- | ---: | ---: |
| A | 6 m³ | 9M ISK |
| B | 5 m³ | 8M ISK |
| C | 5 m³ | 8M ISK |

A pays the most on its own, but the remaining 4 m³ fits neither parcel. **B + C earn 16M ISK**.
That is the best possible haul because every combination containing A earns at most 9M.

## From scan to route

1. **Map the legs.** Exclude avoided and unsafe systems, then find the shortest gate
   paths between stops. Flight time includes pickup and delivery service.
2. **Build a route.** Keep accepted jobs and required stops. Insert new jobs where they fit.
   **Before flight** reserves collateral up front. **At pickup** checks listing expiry and
   releases collateral on delivery. Every candidate we keep passes an independent replay.
3. **Find a ceiling.** The sum of all rewards is a first upper bound. When collateral is
   locked, the wallet can lower it. On a single haul lane, C++ can solve the trip packing
   directly. For shared stops it can move groups of pickups to improve the route.
4. **Search for a better haul.** Usually C++ chooses jobs, then checks stop orders.
   For dense round trips with collateral paid at pickup and no tight deadlines, it can
   choose system visits first. It joins two halves at a common system, then assigns
   pickups and deliveries to visits. An overloaded leg rules out that loading plan.
5. **Tighten an open gap.** If the general exact search stops early with time left,
   price the time each parcel spends in the hold and the collateral it ties up. Try
   another round of route repair even when the wallet solver has no suggested jobs.
   With several workers, try different random seeds within the same time allowance.
   If exact search changed the route, one worker also tries the earlier route.
   Replay each new proposal and keep the best verified result.
   OR-Tools can then count trips between systems and exclude job combinations already
   ruled out. Every proposed route still has to pass replay.

The solver stops proving reward when the verified route meets the ceiling or the exact
search exhausts all better choices. It can then shorten the route for the same jobs.

## How the jobs-first search rules out a route

Suppose two jobs go from Jita to Amarr. The first pays at least as much, needs
no more cargo space or collateral, and has equally generous or later deadlines.
Once the solver has explored routes taking the first, it can skip routes taking
only the second. Replacing the second with the first would work just as well.
It still checks whether **both** can travel. For a fixed set of jobs, parcels
with identical pickup requirements can be collected in one consistent order
when their destinations, resource requirements and time windows also match.

The solver reserves service time for the fewest jobs that could improve the
best reward. It drops rejected jobs from that estimate as it goes. If the route
still needs 12M ISK and an 8M job becomes impossible, three 5M jobs now need
six service stops. A pickup and delivery for the rejected job cannot count.

On a symmetric map, every route has to connect the remaining distinct systems.
Shortcut repeated visits, keeping the current position and any required finish
as endpoints. The intermediate systems form a path, so a minimum spanning tree
between them costs at most as many jumps. Add the cheapest link from the current
position and, for a required finish, the cheapest link to it. If even that total
exceeds the jump budget, no visit order can work. A route that passes the test
still needs a legal pickup and delivery order.

## Extending a search

Repeat Solve or Replan while the previous proposal is current in the desktop app.
The engine replays the old pickup, delivery and waypoint order against the current
graph, clock, cargo, wallet and commitments. It recomputes the reward and finish time.
A valid route sets a floor for the new search. Only more reward or the same reward in
less time can replace it. The new search must establish its own proof.

A changed market or a later departure can invalidate the old route. A fresh scan or
a restart clears the in-memory proposal. Standalone calls are independent unless
the caller passes the earlier result to `RouteOptimizer.solve(previous=result)`.

## How the resource bound works

A 100 m³ ship flying for 60 seconds can supply at most 6,000 m³-seconds of transport.
A 40 m³ parcel with a shortest flight of 30 seconds uses at least 1,200 of those.
During pickup and delivery service, the whole ship is stationary. Deduct mandatory
service once and charge each optional job for its own two stops.

With reusable collateral the same reasoning applies to ISK-seconds in flight. With
up-front collateral use the remaining wallet instead. Any nonnegative weighted sum
of the two constraints holds for every feasible manifest. The solver tries each
resource alone and three mixtures. For each, allow a fraction of the last job in
reward-per-cost order, then round the reward down to integer units. Exact ratios
keep this ceiling valid even above the precision range of floating point. The
smallest of these ceilings is still at least the true optimum.

## Reading the result

**Best reward** means no combination in the search pays more. **Higher reward possible** means
the route passed replay but the proof is open. If **Route details** shows a ceiling of 22M
and your route pays 20M, another search could add at most 2M.

**No route fits** means the requirements conflict. **Search unfinished** means the solver ran
out of time without verifying a route or ruling one out.

Every proof covers the scanned jobs and your settings. **Limited jobs** means the search
excluded candidates. Larger loads can take longer to prove.
A timeout never proves a result. An equally profitable trip might be faster.

## Follow one solve in the code

Start at [RouteOptimizer.solve](../src/eve_courier_optimizer/optimization/route_optimizer.py)
and [trace a case](BENCHMARKS.md#see-where-solve-time-goes). Watch two numbers.
[Replay](../src/eve_courier_optimizer/verification/route_replay.py) verifies what a route earns.
[RewardSearchState](../src/eve_courier_optimizer/optimization/reward_search.py) checks each new
ceiling against that reward. Equality proves the optimum.

| To change… | Start here |
| --- | --- |
| The first route or its repair | [RouteBuilder](../native/route_builder.cpp) |
| Which searches apply | [Eligibility checks](../native/search_policy.cpp) |
| Repeated trips on one lane | [Pack each trip](../native/single_lane_packing.cpp) |
| Jobs first | [Choose contracts](../native/contract_selection.cpp), then [order stops](../native/stop_order_search.cpp) |
| Visits first | [Join round trips](../native/system_itineraries.cpp), then [assign cargo](../native/itinerary_assignment.cpp) |
| Time, space and collateral | [Fractional bound](../src/eve_courier_optimizer/optimization/resource_bound.py) |
| The optional OR-Tools bound | [Trip flow](../native/bounds/trip_flow_bound.cpp) |
