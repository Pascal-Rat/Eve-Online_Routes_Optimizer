# CLI and benchmarks

Run these commands from the repository root with the [virtual environment](../README.md) activated.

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

A C++20 compiler at install time enables the optional [loop search](../src/eve_courier_optimizer/optimization/search/locked_loop.py).
It tests combinations for eligible return trips with collateral locked up front.
The Python planner uses OR-Tools when the extension is unavailable.

```bash
python -m pip install -e ".[dev]"
python -m pytest
python -m benchmarks.run_frozen --time-limit 10
python -m benchmarks.run_empire --time-limit 60 --workers 4
```

Both benchmarks require a verified route and a proof over all eligible jobs.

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

Check matching problem fingerprints, solver settings and `native_loop` availability.
Compare verified reward, reward ceiling and elapsed time separately.
The two-hour Empire transport case has a known optimum of 96,151,527 ISK.
