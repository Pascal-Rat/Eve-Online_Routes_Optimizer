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

1. **Map the legs.** Filter unsafe or avoided systems, then count the shortest gate paths
   between stops. Travel time is jumps × seconds per jump, plus pickup and delivery service.
2. **Build a route.** Keep accepted jobs and required systems. Insert pickup and delivery
   pairs where they add the fewest jumps and fit the hold. **Before flight** reserves all
   collateral up front. **At pickup** checks listing expiry and reuses funds after delivery.
3. **Prove the reward.** C++ groups jobs sharing one haul lane into trips. For collateral
   locked up front, it can calculate the most the wallet could earn ignoring travel.
   A verified route reaching that ceiling is optimal. Otherwise it searches job combinations
   and stop orders, pruning those that cannot beat the current reward.
4. **Bound harder cases.** When needed, C++ loads OR-Tools to find a reward ceiling
   using a simplified tour of systems. The planner tries to turn the proposed contracts
   into a feasible haul. A ceiling alone cannot tell you which gates to fly.
5. **Replay the route.** Python checks each gate and replays cargo, collateral, deadlines
   and reward independently. Once the reward is proven, C++ can try a shorter order
   for the same jobs.

## Reading the result

**Best reward** means no combination in the search pays more. **Higher reward possible** means
the route passed replay but the proof is open. If **Route details** shows a ceiling of 22M
and your route pays 20M, another search could add at most 2M.

**No route fits** means the requirements conflict. **Search unfinished** means the solver ran
out of time without verifying a route or ruling one out.

Every proof covers the scanned jobs and your settings. **Limited jobs** means the search
excluded candidates. The exact stop-order search fits up to 28 selected jobs and mandatory tasks at a time.
Larger pools can still earn proofs through other bounds. A timeout or size limit never proves
a result. An equally profitable trip might be faster.

[C++ search](../native/search.cpp) · [Solver](../src/eve_courier_optimizer/optimization/optimizer.py) ·
[Route replay](../src/eve_courier_optimizer/verification/route_replay.py)
