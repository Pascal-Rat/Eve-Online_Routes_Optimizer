# CLI and benchmarks

## Build from source

For normal play use the [prebuilt wheels](../README.md). To build from source, install
Python 3.12+, a C++20 compiler and the usual platform build tools. In a virtual environment,
run `python -m pip install .` then `eve-courier web`.

On Linux x64 and Windows x64, CMake downloads the OR-Tools C++ 9.15.6755 SDK and
verifies its checksum. To supply it locally, set `ORTOOLS_ROOT` to the extracted SDK
directory before building. Python OR-Tools is only used for development.

## Plan from a scan

```bash
eve-courier scan --region "The Forge" --output contracts.json
eve-courier solve --snapshot contracts.json --output plan.json \
  --start Jita --cargo-m3 62500 --collateral-isk 10B --hours 1 \
  --security highsec --loop --planning-time now
```

Omit `--planning-time now` to replay the scan at its original timestamp.
Use `eve-courier --help` for other commands.

## Check the solver offline

```bash
python -m pip install -e ".[dev]"
python -m pytest
python -m benchmarks.run_frozen --time-limit 10
python -m benchmarks.run_empire --time-limit 60 --workers 4
python -m benchmarks.run_features
python -m benchmarks.run_boundaries
python -m benchmarks.run_startup
```

The boundary checks exercise search limits and verify that an impossible listing leaves
the same jobs, distances and optimal reward. Feature checks compare gate paths, rewards
and flight times with individual rules enabled and disabled. They replay recorded threats
and cannot predict future camps.
Run the startup command in fresh processes to measure the native solver load separately
from model construction and search.

On Linux, install Clang and `.[dev,native]` and run `bash tools/check_native.sh` for formatting,
static analysis and tests under AddressSanitizer and UndefinedBehaviorSanitizer.

| Snapshot | Deep space transport | Blockade runner |
| --- | ---: | ---: |
| Synthetic | 250M ISK | 165M ISK |
| [Empire](../benchmarks/empire_fixture_manifest.json), one hour | 58,000,000 ISK | 25,651,527 ISK |

## Stress the whole engine

Use the development install above. The first command makes a fresh, public Empire scan.
Omit it and both `--snapshot` arguments for a completely offline run.

```bash
python -m benchmarks.capture_empire --output benchmarks/results/market.json
python -m benchmarks.run_torture --snapshot benchmarks/results/market.json --time-limit 0.5 --output benchmarks/results/first.jsonl
python -m benchmarks.run_torture --snapshot benchmarks/results/market.json --retry benchmarks/results/first.jsonl --time-limit 5 --output benchmarks/results/retry.jsonl
python -m benchmarks.torture_report benchmarks/results/{first,retry}.jsonl --output benchmarks/results/report.html
```

Open the HTML locally. Supply existing results in order and omit the retry file if nothing was open.
Each output needs a new filename. Filter with `--suite` or reproduce one input with `--case generated-9328`.
Keep the same snapshot and SDE for retries. Each run also records the solver source and input hashes.

| Suite | Coverage |
| --- | --- |
| small | 2,304 combinations of trip end, commitments, waypoint, pickup expiry, service, hold, parcel limit, wallet, collateral rule and duration. Independent CP-SAT checks. |
| generated, alternate | 72 pairs of maps with only the collateral rule changed. |
| scale | Four markets grown from 8 to 1,025 listings, including the cache, visit-mask and packing limits. |
| empire, snapshot | Archive or supplied scan. Jita and Amarr, three ship profiles, three trip ends, 30–120 minutes, both collateral modes, high or high+low and each available avoidance policy. |

Activity avoids systems with at least ten ship kills. Gates uses recorded gate incidents.
Both exempt the required start and finish. Ship profiles are illustrative. No candidate cap applies.

Solver budgets are soft and exclude preparation and independent checks. The worker watchdog
allows 30 extra seconds. A timeout can leave a valid route with an open proof. The gap is an upper
limit on possible improvement. A crash, failed validation or unfinished independent check exits
nonzero after saving the other rows.

## Replay desktop settings and extend a route

`--desktop` reads the same defaults as the web request handler. The current settings
are 60 seconds, four workers, seed zero and duration refinement enabled. Override the
budget and worker count to compare the same market across machines.

```bash
for workers in 1 4; do
  for seconds in 5 15 60 300; do
    python -m benchmarks.run_torture --desktop --workers "$workers" --time-limit "$seconds" \
      --snapshot benchmarks/results/market.json --suite empire snapshot \
      --case snapshot-Jita-freighter-locked-loop-120-highlow-off \
        empire-Jita-dst-locked-loop-120-high-off snapshot-Jita-br-locked-loop-60-high-off \
        empire-Amarr-br-rolling-open-120-highlow-gates snapshot-Amarr-dst-rolling-fixed-30-high-off \
      --output "benchmarks/results/panel-$workers-$seconds.jsonl"
  done
done
```

Each panel row starts fresh. For a paired extension use the following command.
The initial five seconds and the extra fifteen seconds are separate allowances.
The JSONL includes both observations. The command fails if the extension loses a
verified reward or takes longer to fly at equal reward. The report shows the first
solve and the extension separately. `--retry` selects unfinished inputs for a fresh
solve and checks their fingerprints. It does not import visits from a results file.

```bash
python -m benchmarks.run_torture --desktop --extend-from 5 --time-limit 15 \
  --snapshot benchmarks/results/market.json --suite empire snapshot \
  --case empire-Jita-br-locked-open-120-high-gates snapshot-Jita-br-rolling-loop-120-highlow-off \
    snapshot-Jita-br-rolling-loop-120-highlow-activity snapshot-Jita-freighter-locked-loop-120-highlow-off \
    snapshot-Amarr-br-locked-open-120-highlow-off snapshot-Amarr-freighter-locked-open-60-highlow-off \
  --output benchmarks/results/extensions.jsonl
```

On Linux, `worker_peak_mib` includes the graph and earlier cases in that process.
Run one case per process to isolate its peak. On Windows the field is empty.
Keep separate reports for different snapshots, budgets or worker counts.
The HTML groups by case ID.

## Regression checks

The normal pytest run includes fixed Empire and generated optima, an infeasible
commitment, route extensions and the 1,024/1,025 transition. The single-lane packer
uses an explicit stack through the native 65,535-task maximum. It can skip a job
when an earlier, higher or equal paying job was skipped on the same branch and
uses no more space or collateral. The general trip-flow model still limits its
size to 1,024 tasks and 256 systems. Its exclusion leaves native search available.

Keep an untouched market snapshot for each comparison. Test new maps after deciding
on the algorithm. Record their seeds and use fresh seeds for the next development cycle.
This example uses 36 maps from the December evaluation.

```bash
python -m benchmarks.run_generalization --input-seeds {20401..20436} \
  --workers 1 --time-limit 1 --solver-seed 47 --output maps.jsonl
python -m benchmarks.compare_results --baseline old.jsonl --candidate new.jsonl --fail-on-regression
```

The comparator checks matching inputs, solver settings and extension settings.
It rejects contradictory bounds and unverified routes, and accepts paired proofs
of infeasibility. The optional switch fails if the minimum verified reward or the
fraction of runs proving optimality drops in any group. Repeat timing-sensitive
cases in isolation before attributing a change to the solver.

## See where solve time goes

```bash
python -m benchmarks.measure_pipeline --input-seeds 9302 9304 9305 9307 --seed 47 --time-limit 5
python -m benchmarks.measure_pipeline --cases clustered_rolling --workers 4
```

Each row shows phase time, verified reward and the current ceiling. **Decision** explains
the search method or fallback. **States** counts search nodes. **Exclusions** counts
proven impossible groups passed to OR-Tools.
Use `--output trace.jsonl` for machine-readable results.

All phases share one deadline. Initial repair and post-search repair can each use a quarter of the time remaining at their start.
When the trip model fits, exact search reserves up to half the remaining time for
repair and OR-Tools, capped at 10 seconds by default. The reward benchmarks skip duration refinement unless enabled.

## Compare revisions

Run the first command on each revision with a fresh output filename, then compare the files.

```bash
python -m benchmarks.run_stress --time-limit 10 --seed 17 --workers 4 --output new.jsonl
python -m benchmarks.compare_results --baseline old.jsonl --candidate new.jsonl
python -m benchmarks.run_generalization --input-seeds {9301..9312} --solver-seed 47 --time-limit 5 --output maps.jsonl
```

Check matching problem fingerprints, solver settings and `native_engine` availability.
Compare verified reward, reward ceiling and elapsed time separately.
Known optima include 96,151,527 ISK for the two-hour Empire transport and 25,330
reward units for `clustered_rolling` with seed 17 (40 jobs in 600 seconds).

## When the stop tree helps

The [stop-order search](../native/stop_order_search.cpp) tries a minimum spanning tree
on symmetric maps with 7–24 unfinished tasks when the crossing bound is unavailable.
The scan is quadratic in distinct stops. The upper cutoff bounds it at 48 stops.
Outside the window the solver still searches every order it cannot rule out.

We replayed 216 hard market cases from the constructed route, allowing 2,097,152
stop-order states per case. The default window completed 18 reward proofs, compared
with 10 without the tree, 22 starting at five tasks and 11 starting at nine.
Starting at five also cost more CPU in that run. No case reached 20 tasks, so
the data cannot establish the best upper cutoff. The tests at 6, 7, 24 and 25
tasks check correctness on both sides of the window.

Before changing either cutoff, compare verified rewards and proofs at equal wall
time on separate markets. A state count alone omits the cost of each tree scan.
