"""Regression checks for the benchmark harness, independent of machine speed."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from benchmarks.run_torture import open_cases
from benchmarks.torture.measurement import check_optimum, measure, verify_result
from benchmarks.torture.scenarios import (
    generated_cases,
    market_cases,
    scale_cases,
    small_cases,
)
from benchmarks.torture.worker import run_cases
from benchmarks.torture_report import observations, render
from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig


def test_matrix_has_stable_unique_keys_and_no_silent_sampling() -> None:
    for cases, size in (
        (small_cases(), 2304),
        (generated_cases(), 72),
        (generated_cases(swap_collateral=True), 72),
        (scale_cases(), 64),
        (market_cases(None), 648),
    ):
        keys = [case.key for case in cases]
        assert len(keys) == len(set(keys)) == size


def test_paired_maps_keep_wallet_and_change_only_acceptance_rule() -> None:
    original = next(generated_cases())
    alternate = next(generated_cases(swap_collateral=True))
    assert original.name == alternate.name
    graph, before = original.prepare()
    other, after = alternate.prepare()
    assert graph.adjacency == other.adjacency
    assert before.constraints.collateral_mode != after.constraints.collateral_mode
    assert (
        replace(before.constraints, collateral_mode=after.constraints.collateral_mode)
        == after.constraints
    )


def test_small_case_checks_reward_and_replay_independently() -> None:
    case = next(small_cases())
    config = SolverConfig(max_time_seconds=5)
    row = measure(case, config)
    assert row["reference_status"] == "checked"
    assert row["reward"] == row["reference_reward"] == 125
    graph, problem = case.prepare()
    result = RouteOptimizer(problem, graph, config=config).solve()
    with pytest.raises(ValueError, match="independent optimum"):
        check_optimum(result, 124)
    with pytest.raises(ValueError, match="replay disagrees"):
        verify_result(graph, problem, replace(result, finish_seconds=result.finish_seconds + 1))
    with pytest.raises(ValueError, match="changed"):
        measure(case, config, expected="another map")


def test_a_failed_case_does_not_cancel_the_next_case() -> None:
    first, second = list(scale_cases())[:2]
    failed, succeeded = list(
        run_cases(
            [first, second], SolverConfig(max_time_seconds=3), {first.key: "stale"}, watchdog=30
        )
    )
    assert failed["status"] == "error" and "fingerprint" in str(failed["error"])
    assert succeeded["verified"] and succeeded["case"] == second.key


def test_report_preserves_first_sweep_and_catches_mismatched_retries(tmp_path: Path) -> None:
    first = tmp_path / "first.jsonl"
    retry = tmp_path / "retry.jsonl"
    entry = dict(case="sample", status="feasible_not_proven", fingerprint="original")
    first.write_text(json.dumps(entry) + "\n")
    retry.write_text(json.dumps(dict(entry, status="proven_optimal")) + "\n")
    assert open_cases(first) == {"sample": "original"}
    assert open_cases(retry) == {}
    assert len(observations([first, retry])) == 1
    retry.write_text(json.dumps(dict(entry, fingerprint="changed")))
    with pytest.raises(ValueError, match="changed inputs"):
        render([first, retry])


def test_failure_text_cannot_end_the_data_element(tmp_path: Path) -> None:
    run = tmp_path / "failure.jsonl"
    run.write_text(json.dumps(dict(case="broken", status="error", error="</script><img src=x>")))
    assert "</script><img" not in render([run])


def test_desktop_retries_use_the_actual_web_config_and_keep_both_attempts(tmp_path: Path) -> None:
    from benchmarks.run_torture import solver_config
    from eve_courier_optimizer.web.requests import read_solver_config

    config = solver_config(True, None, None, None, False)
    assert config == read_solver_config({})
    assert solver_config(True, 1, 2, None, False) == read_solver_config(
        {"time_limit": 1, "workers": 2}
    )
    assert solver_config(False, None, None, None, False).random_seed == 47
    case = next(small_cases())
    row = measure(case, config, extend_from=0.1)
    path = tmp_path / "extension.jsonl"
    path.write_text(json.dumps(dict(case=case.key, **row)) + "\n")
    pair = observations([path])[0]
    assert isinstance(pair["first"], dict) and isinstance(pair["last"], dict)
    assert pair["first"]["seconds"] == 0.1 and pair["last"]["seconds"] == 60
    assert pair["first"]["reward"] == pair["last"]["reward"] == 125


def test_frozen_market_and_synthetic_regressions() -> None:
    from benchmarks.run_torture import catalog, solver_config

    expected = {
        "empire-Jita-br-rolling-open-120-highlow-gates": 8_425_000_000,
        "empire-Jita-dst-locked-loop-60-high-off": 5_800_000_000,
        "generated-9301": 6850,
        "alternate-9304": 3950,
        "small-locked-loop-accepted-via1-service0-expiry10-slots1-wallet70-hold40-time55": None,
    }
    suites = ["empire", "generated", "alternate", "small"]
    cases = {case.key: case for case in catalog(suites, None) if case.key in expected}
    assert cases.keys() == expected.keys()
    config = solver_config(True, 5, None, None, False)
    for key, reward in expected.items():
        row = measure(cases[key], config, extend_from=0.1)
        assert row["status"] == ("proven_infeasible" if reward is None else "proven_optimal")
        assert row["reward"] == row["bound"] == reward
