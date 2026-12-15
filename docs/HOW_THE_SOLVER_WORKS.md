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
5. **Tighten an open gap.** Only if the search is unfinished, OR-Tools counts trips
   between systems, accounting for hold space and job combinations already ruled out.
   It can suggest jobs and lower the ceiling. The route still has to pass replay.

The solver stops proving reward when the verified route meets the ceiling or the exact
search exhausts all better choices. It can then shorten the route for the same jobs.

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
| The optional OR-Tools bound | [Trip flow](../native/bounds/trip_flow_bound.cpp) |
