# Reading the courier planner

Start with [CourierPlanner](../src/eve_courier_optimizer/application/planner.py).
The CLI and browser use the same operations. A useful first trace is to follow one contract
from a market snapshot to an accepted shipment, then see what happens when the market changes.

## Follow one contract

1. **Scan.** [The scanner](../src/eve_courier_optimizer/eve/contract_scan.py) freezes listings
   and observations into a `ContractSnapshot`. A `PublicCourierContract` names stations.
   Resolving both stations adds their systems and produces a `RoutableContract`.
2. **Rank.** [Candidate selection](../src/eve_courier_optimizer/routing/candidates.py)
   checks eligibility and scores the trip to each pickup and onward to its delivery.
   `CandidatePool` keeps the scores and the reason counts for every exclusion. Displaying
   the ranking leaves the input order for a solve untouched.
3. **Solve.** [RouteProblem](../src/eve_courier_optimizer/routing/route_problem.py)
   adds the permitted distances between all relevant systems, including mandatory stops.
   [RouteOptimizer](../src/eve_courier_optimizer/optimization/optimizer.py) searches for
   a route and a proof. A `RoutePlan` pairs that result with its exact inputs.
4. **Arm.** The planner replays the route at departure. In locked mode each selected contract
   becomes an `ActiveShipment` with a fixed deadline. In rolling mode that happens at pickup.
5. **Record progress and replan.** [CourierTrip](../src/eve_courier_optimizer/application/courier_trip.py)
   records the pilot's position, accepted shipments, completed IDs and remaining time.
   A fresh observation may replace the public listings. Accepted work stays mandatory, and
   completed contracts stay excluded even if the market still lists them.

For example, after a locked acceptance the funds are reserved and the pickup is still due.
Recording pickup increases the cargo load and removes the origin from the obligations for
that shipment. Its deadline stays fixed. The trip can now be replanned without revisiting
that origin or reserving the same collateral twice.

## Where to make a change

| Question | Code to read first |
| --- | --- |
| What does a contract, shipment or load mean? | [Contracts and shipment load](../src/eve_courier_optimizer/domain/contracts.py) |
| What counts as a required stop? | [Planning constraints](../src/eve_courier_optimizer/domain/planning.py) |
| How are money and volume rounded? | [Integer units](../src/eve_courier_optimizer/domain/units.py) |
| Which gates can be used? | [Security rules](../src/eve_courier_optimizer/domain/security.py) and [permitted paths](../src/eve_courier_optimizer/routing/universe.py) |
| How do we read the map or interpret one reported loss? | [Static data](../src/eve_courier_optimizer/routing/static_data.py) and [gate observations](../src/eve_courier_optimizer/eve/gate_threats.py) |
| What changes at pickup or delivery? | [Route events](../src/eve_courier_optimizer/optimization/models/events.py) for search, [replay](../src/eve_courier_optimizer/verification/route_replay.py) for the independent check |
| How do we find a better route or prove a ceiling? | [Optimization guide](OPTIMIZATION.md) and [benchmark guide](BENCHMARKS.md) |
| Where do command options become operations? | [CLI arguments](../src/eve_courier_optimizer/cli/arguments.py) and [commands](../src/eve_courier_optimizer/cli/commands.py) |
| When can a browser request change saved state? | [Request decoding](../src/eve_courier_optimizer/web/requests.py), [computation](../src/eve_courier_optimizer/web/operations.py) and [workspace publication](../src/eve_courier_optimizer/web/workspace.py) |
| Which code updates the browser? | [User actions](../src/eve_courier_optimizer/web/assets/app.js), [job progress](../src/eve_courier_optimizer/web/assets/jobs.js), [workspace](../src/eve_courier_optimizer/web/assets/workspace_view.js) and [itinerary](../src/eve_courier_optimizer/web/assets/route_view.js) |

## Checks that protect these boundaries

- [Dependency tests](../tests/python/test_architecture.py) keep the domain independent,
  keep replay outside the optimizer and check that opening either interface leaves OR-Tools unloaded.
- [Ranking tests](../tests/python/routing/test_candidates.py) compare the eligible jobs and
  exclusion counts with full preparation and check which paths were requested.
- [Event tests](../tests/python/optimization/test_events.py) cover timing and resource changes.
  [Small exhaustive comparisons](../tests/python/optimization/test_event_model.py) check the
  solver against independently enumerated routes. When changing a rule, exercise it on both paths.
- [Browser acceptance tests](../tests/browser/test_plan_acceptance.py) cover replacement plans,
  old tabs and applying a refreshed policy during a live trip.
