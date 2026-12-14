# Optimization and proof

Start with [the worked example](HOW_THE_SOLVER_WORKS.md) or go straight to
[RouteOptimizer.solve](../src/eve_courier_optimizer/optimization/optimizer.py).
The objective is committed reward plus the sum of rewards on selected optional contracts.
All comparisons use integer hundredths of an ISK.

## One route and one ceiling

[SearchEvidence](../src/eve_courier_optimizer/optimization/proof_certificate.py) retains
the best independently replayed route and the lowest valid reward ceiling. A better route
raises the first number. A relaxation or exact search can lower the second. Equality proves
optimality for the recorded scope. A ceiling below a verified reward is an error.

| Step | What it contributes | When it runs |
| --- | --- | --- |
| [Insertion](../src/eve_courier_optimizer/optimization/search/route_insertion.py) | A usable route even on a short budget | First, then again with proposed jobs if needed |
| [Batch packing](../src/eve_courier_optimizer/optimization/search/haul_batches.py) | An exact solve for one shared haul lane | Large locked problems with one lane and no mandatory work or binding windows |
| [Closed-loop search](../src/eve_courier_optimizer/optimization/search/locked_loop.py) | Exact selection and visit order for sparse return trips | Eligible locked loops where the batch solver declined |
| [System tour](../src/eve_courier_optimizer/optimization/models/system_tour.py) | An optimistic reward ceiling and a set of jobs to try | Once on larger problems still open |
| [Event model](../src/eve_courier_optimizer/optimization/models/pickup_delivery.py) | A general search over selections and action order | Whenever the gap remains open and time remains |
| [Route replay](../src/eve_courier_optimizer/verification/route_replay.py) | Independent checks against the full problem and gate graph | Before accepting any proposed route |

The initial ceiling is the sum of all rewards. If a valid route earns it, no selection
search is needed. Below 20 optional jobs the general model handles remaining gaps directly.
On larger problems at most one compact solver runs. When a seed already serves at least as
many jobs as there are distinct endpoints, the system tour takes priority over loop search.
This scheduling choice never removes contracts from the problem.

## Finding a better route

Construction starts from accepted shipments and required visits. The planner tries jobs
by solo reward rate, total reward and reward per unit of collateral. Each insertion scans
the route once. At a possible delivery it remembers the cheapest earlier pickup since the
last capacity violation. It also checks a pickup and delivery in the same gap. The schedule
is recomputed after insertion because a detour can break a later deadline.

After the system tour, the same operation can remove and reinsert pairs of actions. It
tries shuffled and reward-ranked proposals and periodically considers all jobs in reward-biased random
order. Required visits survive removal of the last optional action at that system. Active
cargo and committed funds start on the ship's account. An accepted pickup cannot charge
collateral twice. Only a successful replay can improve the incumbent. A failed repair
establishes nothing about feasibility.

## Why the compact searches are exact

**One haul lane.** With fixed endpoints and no binding deadlines, unloading every parcel on
arrival frees capacity. Useful movement consists of an approach, loaded trips, intervening
returns and a final leg. The horizon bounds the number of trips. The model assigns each
selected job to one trip and enforces cargo, parcel count, locked funds and service time.
Interchangeable trips can be sorted by total reward.

**Locked return trips.** The optional [C++20 search](../src/eve_courier_optimizer/optimization/search/loop.cpp)
requires a complete symmetric shortest-path metric, a fixed return to the start, no active
work or waypoints and no delivery deadline before the horizon.

1. Enumerate sets in decreasing individual reward order. This fixes a unique enumeration
   order for each set while leaving the flying order free.
2. Sum the largest remaining rewards to bound how few extra jobs could beat the incumbent.
   Reserve both service events for at least that many jobs. If the forced jobs cannot fit
   even with all other travel omitted, no winning extension containing them can fit.
   Shortcutting omitted visits cannot increase distance.
3. For each forced set, search pickups and deliveries subject to cargo and parcel limits.
   Unload on arrival. Among identical locations, pending sets and onboard sets, fewer jumps
   dominates. Cache entries are compared only within one forced-set search.
4. Two parcels above half capacity cannot share a trip back to the depot. For those returns,
   charge separate round trips, allowing the first departure to save the current distance
   from home. If a heavy return is already aboard it must reach home first.

The extension declines invalid metrics, out-of-range values and inputs over 256 jobs or
systems. A timeout or a need to represent more than 28 simultaneous forced jobs interrupts
the proof. The best replayable witness can survive. No smaller pool is substituted.

## Where the system ceiling comes from

A valid flight can be shortened to a tour of the distinct required endpoints. The tour
reserves action service time but relaxes order and exact resource trajectories. It can
therefore overestimate achievable reward. Its chosen IDs are suggestions for insertion.

[Selection conflicts](../src/eve_courier_optimizer/optimization/models/selection_bounds.py)
and [capacity bounds](../src/eve_courier_optimizer/optimization/models/capacity.py) tighten
the ceiling. Both models use the same [reward calculation](../src/eve_courier_optimizer/optimization/models/reward.py).

- **Interactions between jobs.** Test the six legal interleavings of two pickups and two
  deliveries. If all fail even after other optional work is dropped, the pair cannot coexist.
  At most one member of a mutually incompatible group can be chosen.
- **Transport work.** Demand times carrying distance cannot exceed capacity times available
  travel. In a symmetric graph, distance to a pivot changes by at most one per jump. Over
  travel of length T with net change D, positive progress is at most (T + D) / 2.
- **Whole crossings.** A loop carrying three 40 m³ parcels across a gate in a 100 m³ ship
  needs two outward trips and two returns. Counting integer crossings across distance layers
  captures that extra return. Each pivot separately bounds the real flight. Adding different
  pivots together or charging real crossings against the shortened tour would be unsafe.

## Complete event model

[EventCatalog](../src/eve_courier_optimizer/optimization/models/events.py) describes every
stop once for insertion and exact search. An already collected shipment needs only a
delivery. An accepted shipment awaiting pickup needs both stops but has already reserved
collateral. Replay checks these rules independently against the original contracts.

CP-SAT uses one circuit over pickup, delivery, waypoint, start and finish events. A fixed
artificial finish-to-start arc closes the circuit. Skipped optional events use self-loops.
A selection Boolean enables both actions of a contract. Active deliveries and unpicked
active pickups are mandatory. Required waypoints take zero service time.

For a real arc, arrival at the next event equals current arrival plus service and shortest
permitted travel. Event order increases by one, so even zero-time visits respect precedence.
Cargo, parcels and rolling collateral change at each event. Locked collateral instead covers
every selected and active job at departure. The finish allows no undelivered cargo. A free
finish adds no travel. The [domain rules](DOMAIN.md) define expiry and delivery windows.

## Proof interpretation and budgets

One monotonic deadline covers construction, model building, search and checks. The compact
search gets up to two seconds and a quarter of remaining time. The system tour gets up to
ten seconds and half the remainder. Repair gets up to two seconds and half the remainder.
The complete event model can use the balance. Construction and solver shutdown are cooperative,
so elapsed time can exceed the limit slightly.

On CP-SAT interruption without a solution only explicit bound events count. The default
zero in an unknown response has no proof value. A smaller model's infeasibility can only
prove global infeasibility if every valid route projects to that model.

After a reward proof, optional duration refinement reorders the winning jobs within the
remaining allowance. No claim is made about the fastest equally rewarding selection.
[Exhaustive enumeration](../src/eve_courier_optimizer/verification/exhaustive_optimum.py)
independently checks small supported locked cases when time permits.
