# Reproducible benchmarks

Use the same snapshot, graph, planning rules, solver seed, workers and time allowance.
The [worked example](HOW_THE_SOLVER_WORKS.md) explains why a better route and a lower
ceiling are separate improvements. A verified route with a gap is still an open proof.

## Workloads and hard checks

From the repository root, use Python 3.12+ in an activated environment. Install a C++20
compiler before the editable installation to exercise the locked-loop search. CI checks
that the extension loads so a missing compiler cannot silently skip its regressions.

```bash
python -m pip install -e ".[dev]"
python -m benchmarks.run_frozen --time-limit 10
python -m benchmarks.run_empire --time-limit 60 --workers 4
python -m pytest tests/python/optimization/test_locked_loop.py --no-cov
```

| Input | Expected result |
| --- | --- |
| Frozen synthetic graph with gate threats | DST 250M ISK and blockade runner 165M ISK, each with 12 eligible jobs |
| One-hour Jita loops, 421 observed Empire couriers | DST 58,000,000 ISK on 96 eligible jobs and blockade runner 25,651,527 ISK on 48 |
| Two-hour Jita DST loop, twice the collateral | 96,151,527 ISK, 119 eligible jobs and the pinned problem fingerprint |

Both gold runners require verified, untruncated proofs. The native loop test checks the
two-hour result separately and compares random small searches with exhaustive enumeration.
An unsupported metric, timeout or state limit cannot certify a partial loop search.
The [Empire manifest](../benchmarks/empire_fixture_manifest.json) pins the August 2026
observation and SDE build 3458726. No live scan is needed.

## Before and after

One Linux x86-64 run on Python 3.12.16 and OR-Tools 9.15 compared the previous
[main revision](https://github.com/Pascal-Rat/Eve-Online_Routes_Optimizer/commit/5283edb8ec218fda0c37345e029e099cb7c2b4fe)
with the simplified planner using its compiled extension. Both used seed 17, four workers,
ten seconds per solve and no duration refinement. All eight fingerprints matched.
Times include preparation and vary by machine. Empire rewards are ISK. Other rows use
the synthetic generator's integer units.

| Case | Previous reward | New reward | New ceiling | Previous → new seconds |
| --- | ---: | ---: | ---: | ---: |
| DST | 58,000,000 | 58,000,000 | 58,000,000 | 1.11 → 0.25 |
| DST two hours | 94,396,894 | 96,151,527 | 96,151,527 | 10.37 → 0.50 |
| DST rolling | 58,000,000 | 58,000,000 | 58,000,000 | 1.60 → 1.53 |
| Blockade runner rolling | 25,651,527 | 25,651,527 | 25,651,527 | 0.58 → 0.44 |
| One haul lane | 7,371 | 7,371 | 7,371 | 0.47 → 0.33 |
| Clustered locked | 15,040 | 15,129 | 15,129 | 9.01 → 0.07 |
| Clustered rolling | 21,557 | 24,498 | 27,533 | 10.07 → 8.05 |
| Clustered waypoints | 14,741 | 15,129 | 15,129 | 8.55 → 0.07 |

Proofs increased from four to seven. Clustered rolling remains open. Its achieved reward
can vary with scheduling. Seed 71 also proved the shared lane at 7,776 and both clustered
locked and waypoint routes at 14,617. The rolling route reached 21,705 against 26,235.

## Generated routes

Each pair below used matching problem fingerprints, four workers and the same time limit.
All returned routes passed replay. These are single paired observations per seed. The
earlier experiment used the previous solver with an experimental insertion routine.

| Input seeds | Compared with | Seconds | Solver seed | Better / equal / worse reward | Proofs |
| --- | --- | ---: | ---: | ---: | ---: |
| 4801–4804 | Insertion experiment | 10 | 41 | 0 / 4 / 0 | 1 → 1 |
| 7201–7212 | Insertion experiment | 5 | 29 | 2 / 10 / 0 | 5 → 5 |
| 9301–9312 | Previous main | 5 | 47 | 7 / 5 / 0 | 4 → 5 |

Two ceilings were weaker with unchanged rewards. Seed 7209 earned 6,150 with a ceiling
of 8,362 versus 7,319 in the experiment. Seed 9303 earned 5,504 with a ceiling of 6,030
versus 5,862 on the previous main. Both proofs were open in both versions. Removing the
repeated fixed-selection checks trades away some opportunities to tighten a ceiling.

## Why keep the bounds?

With only the system tour running, a 2.5-second allowance and seed 17, removing pair
and clique conflicts left a 70,079,602 ISK ceiling on rolling DST. With those conflicts
the ceiling reached 58,000,000 ISK. Removing whole-trip crossing constraints raised the
clustered rolling ceiling from 27,533 to 27,981 and weakened five of twelve generated
ceilings on seeds 7201–7212. These are individual observations. Time-limited results
can change with hardware and scheduling.

## Compare revisions

```bash
python -m benchmarks.run_stress --time-limit 10 --seed 17 --workers 4 --output stress.jsonl
python -m benchmarks.run_stress --time-limit 10 --seed 71 --workers 4 \
  --cases corridor_capacity clustered_locked clustered_rolling clustered_waypoints
python -m benchmarks.measure_pipeline --repeat 3 --output timings.jsonl
python -m benchmarks.compare_results --baseline old.jsonl --candidate stress.jsonl
```

Use a new filename for each campaign. Output appends one JSON object per run. The comparator
requires matching configurations and fingerprints and rejects unverified routes. Historical
revisions with retired configuration keys require a separate comparison of shared settings,
as in the table above. Check the recorded `native_loop` flag as well as the source hash.

The stress timer includes preparation. The generated-case timer starts after preparation.
In both, `solver_wall` covers the optimization from construction through optional checks.
Model building and solver shutdown can slightly overrun the cooperative deadline.
`measure_pipeline` builds both models without solving to isolate construction costs.
Normal planning can skip both.

## Generalization checks

```bash
python -m benchmarks.run_generalization --input-seeds 9301 9302 9303 9304 \
  --solver-seed 47 --time-limit 5 --workers 4 --output generated.jsonl
python -m pytest tests/python/optimization/test_threat_routing.py --no-cov
```

Generated cases vary topology, deadlines, waypoints, active shipments and finishes.
They omit threat observations. The frozen workloads and separate gate-path tests cover
threat-aware routing. Compare every reward, ceiling, proof and fingerprint. Use new seeds
for a holdout after inspecting results. Never branch on benchmark names or expected rewards.
