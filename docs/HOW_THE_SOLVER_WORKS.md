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
3. **Prove the reward.** The C++ search discards combinations that cannot beat the best
   verified route. For each promising set it checks possible stop orders, tracking cargo,
   funds and deadlines. A trip can end at the start, at another system or anywhere.
4. **Handle harder cases.** A shared lane can be solved in batches. For dense routes or
   unfinished searches, OR-Tools can bound the reward with a simplified system tour.
   The planner removes and reinserts jobs to try to reach that ceiling. If needed, CP-SAT
   searches individual pickups and deliveries. A search limit alone never proves a result.
5. **Replay every candidate before accepting it.** Python independently checks the gate path,
   cargo, collateral, deadlines and reward. After proving the reward, the planner can try
   a shorter order for the same jobs.

## Reading the result

**Best reward** means no combination in the search pays more. **Higher reward possible** means
the route passed replay but the proof is open. If **Route details** shows a ceiling of 22M
and your route pays 20M, another search could add at most 2M.

**No route fits** means the requirements conflict. **Search unfinished** means the solver ran
out of time without verifying a route or ruling one out.

Every proof covers the scanned jobs and your settings. **Limited jobs** means the search
excluded candidates. A reward proof leaves open whether an equally profitable trip could be faster.

[C++ search](../native/search.cpp) · [Solver](../src/eve_courier_optimizer/optimization/optimizer.py) ·
[Route replay](../src/eve_courier_optimizer/verification/route_replay.py)
