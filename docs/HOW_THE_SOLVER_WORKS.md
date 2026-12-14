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

1. **Map the legs.** Remove disallowed systems, then find shortest stargate paths between stops.
   Travel time is jumps × seconds per jump, plus service time for each pickup and delivery.
2. **Build a first route.** Start with accepted work and required systems. Try inserting each
   new pickup and a later delivery. Check how much cargo and collateral each leg needs.
3. **Look for a better combination.** For large searches, a simplified tour of systems can
   set a reward ceiling by relaxing pickup order. The planner tries to turn those jobs into
   a valid trip. If needed, OR-Tools CP-SAT searches individual pickups and deliveries.
   Special searches can solve a shared haul lane or a return trip with collateral locked up front earlier.
4. **Replay the route.** An independent check follows the itinerary, verifying travel, pickup
   order, cargo, collateral, deadlines and reward.

## Reading the result

**Best reward** means no combination in the search pays more. **Higher reward possible** means
the route passed replay but the proof is open. If **Route details** shows a ceiling of 22M
and your route pays 20M, another search could add at most 2M.

**No route fits** means the requirements conflict. **Search unfinished** means the solver ran
out of time without verifying a route or ruling one out.

Every proof covers the scanned jobs and your settings. **Limited jobs** means the search
excluded candidates. A reward proof leaves open whether an equally profitable trip could be faster.

[Search code](../src/eve_courier_optimizer/optimization/optimizer.py) ·
[Route replay](../src/eve_courier_optimizer/verification/route_replay.py)
