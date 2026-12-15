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
