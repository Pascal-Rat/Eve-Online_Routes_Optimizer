# CLI and benchmarks

## Build from source

For normal play use the [prebuilt wheels](../README.md). To build from source, install
Python 3.12+, a C++20 compiler and the usual platform build tools. In a virtual environment,
run `python -m pip install .` then `eve-courier web`.

CMake downloads a checksum-pinned OR-Tools C++ 9.15.6755 SDK on Linux x64, macOS
(Apple Silicon or Intel) and Windows x64. To supply it locally, set `ORTOOLS_ROOT` to the
extracted SDK directory before building. Python OR-Tools is only used for development.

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

## See where solve time goes

```bash
python -m benchmarks.measure_pipeline --input-seeds 9302 9304 9305 9307 --seed 47 --time-limit 5
python -m benchmarks.measure_pipeline --cases clustered_rolling --workers 4
```

Each row shows phase time, verified reward and the current ceiling. **Decision** explains
the search method or fallback. **States** counts search nodes. **Exclusions** counts
proven impossible groups passed to OR-Tools.
Use `--output trace.jsonl` for machine-readable results.

All phases share one deadline. Initial repair can use a quarter of the remaining time.
When the trip model fits, exact search reserves up to half the remaining time for
OR-Tools, capped at 10 seconds by default. The reward benchmarks skip duration refinement.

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
