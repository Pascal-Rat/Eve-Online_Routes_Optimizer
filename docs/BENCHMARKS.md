# CLI and benchmarks

## Build from source

[Download and extract the source](https://github.com/Pascal-Rat/Eve-Online_Routes_Optimizer/archive/refs/heads/main.zip).
In the project folder, activate a Python 3.12+ virtual environment. Run `python -m pip install .`
with a C++20 compiler, then `eve-courier web`. The [prebuilt wheels](../README.md) include the engine.

Without a compiler, set `EVE_COURIER_PORTABLE=1` before installing in a clean checkout.
This uses Python for routing and insertion, with OR-Tools for exact optimization.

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
```

The feature checks compare gate paths, rewards and flight times with individual rules
enabled and disabled. They replay recorded threats and cannot predict future camps.

On Linux, install `.[dev,native]` and run `bash tools/check_native.sh` for formatting,
static analysis and tests under AddressSanitizer and UndefinedBehaviorSanitizer.

| Snapshot | Deep space transport | Blockade runner |
| --- | ---: | ---: |
| Synthetic | 250M ISK | 165M ISK |
| [Empire](../benchmarks/empire_fixture_manifest.json), one hour | 58,000,000 ISK | 25,651,527 ISK |

## Compare revisions

Run the first command on each revision with a fresh output filename, then compare the files.

```bash
python -m benchmarks.run_stress --time-limit 10 --seed 17 --workers 4 --output new.jsonl
python -m benchmarks.compare_results --baseline old.jsonl --candidate new.jsonl
```

Check matching problem fingerprints, solver settings and `native_engine` availability.
Compare verified reward, reward ceiling and elapsed time separately.
The two-hour Empire transport case has a known optimum of 96,151,527 ISK.
