from __future__ import annotations

import json
from pathlib import Path

import pytest

from benchmarks.compare_results import compare
from benchmarks.run_empire import FIXTURE as EMPIRE_FIXTURE
from benchmarks.run_empire import load_empire_graph
from benchmarks.run_frozen import EXPECTED_REWARDS, run_benchmark_scenarios
from eve_courier_optimizer.domain import ProofStatus
from eve_courier_optimizer.eve.snapshot_file import read_snapshot


def test_frozen_dst_and_blockade_runner_targets_prove_global_optimality() -> None:
    results = run_benchmark_scenarios(time_limit_seconds=10.0)
    assert [result.name for result in results] == [
        "dst_highsec_10b_1h_gank_aware",
        "br_high_low_5b_1h_gank_aware",
    ]
    for result in results:
        assert result.status is ProofStatus.PROVEN_OPTIMAL
        assert result.scope_untruncated
        assert result.feasibility_verified
        assert result.eligible_contracts > 0
        assert result.selected_contracts > 0
        assert result.reward_isk == EXPECTED_REWARDS[result.name]


def test_realistic_empire_fixture_has_complete_declared_scope() -> None:
    graph = load_empire_graph()
    snapshot = read_snapshot(EMPIRE_FIXTURE)

    empire_regions = graph.empire_region_ids()
    assert snapshot.sde_build_number == graph.metadata.build_number == 3_458_726
    assert set(snapshot.region_ids) == empire_regions
    assert set(snapshot.threat_coverage_region_ids) == empire_regions
    assert snapshot.threat_incomplete_region_ids == ()
    assert len(snapshot.region_ids) == 24
    assert len(snapshot.contracts) == 421
    assert len(snapshot.gate_threat_events) == 250


@pytest.mark.parametrize("changed", [{"fingerprint": "different"}, {"config": {"workers": 8}}])
def test_benchmark_comparison_rejects_non_equivalent_runs(
    tmp_path: Path, changed: dict[str, object]
) -> None:
    row = {
        "case": "example",
        "seed": 17,
        "seconds": 0.5,
        "workers": 4,
        "fingerprint": "fixed",
        "config": {"workers": 4},
        "verified": True,
        "reward": 100,
        "bound": 120,
        "elapsed": 0.6,
        "status": "feasible_not_proven",
    }
    baseline, candidate = tmp_path / "baseline.jsonl", tmp_path / "candidate.jsonl"
    baseline.write_text(json.dumps(row) + "\n")
    candidate.write_text(json.dumps(row) + "\n")
    assert "100 → 100" in compare([baseline], [candidate])
    candidate.write_text(json.dumps({**row, **changed}) + "\n")
    with pytest.raises(ValueError, match="non-equivalent"):
        compare([baseline], [candidate])


@pytest.mark.parametrize(
    ("case", "seed", "reward_floor"),
    [
        ("empire_dst_rolling", 71, 5_800_000_000),
        ("clustered_locked", 71, 14_617),
        ("clustered_waypoints", 17, 15_129),
    ],
)
def test_search_proves_clustered_and_rolling_stress_rewards(
    case: str, seed: int, reward_floor: int
) -> None:
    from benchmarks.run_stress import prepare_case
    from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig

    graph, problem = prepare_case(case, seed=seed)
    result = RouteOptimizer(
        problem,
        graph,
        config=SolverConfig(
            max_time_seconds=10, random_seed=seed, minimize_finish_time_after_proof=False
        ),
    ).solve()
    assert result.certificate.feasibility_verified and result.certificate.scope_untruncated
    assert result.total_reward_units == result.certificate.best_bound_units == reward_floor


# Seed 21 allows up to 23 legs, but the grid admits only even return trips.
@pytest.mark.parametrize(("seed", "optimum"), [(17, 25_330), (21, 21_398)])
def test_clustered_rolling_proves_reward_with_all_contracts_in_scope(
    seed: int, optimum: int
) -> None:
    from benchmarks.run_stress import prepare_case
    from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig

    graph, problem = prepare_case("clustered_rolling", seed=seed)
    plan = RouteOptimizer(
        problem,
        graph,
        config=SolverConfig(
            random_seed=seed,
            num_workers=4,
            max_time_seconds=45,
            minimize_finish_time_after_proof=False,
        ),
    ).solve()
    assert plan.certificate.status is ProofStatus.PROVEN_OPTIMAL
    assert plan.certificate.feasibility_verified and plan.certificate.scope_untruncated
    assert plan.certificate.best_bound_units == plan.total_reward_units == optimum


@pytest.mark.parametrize(
    ("seed", "reward"), [(9302, 6831), (9304, 9995), (9305, 13388), (9307, 10600)]
)
def test_generated_proofs_with_reusable_collateral(seed: int, reward: int) -> None:
    from benchmarks.run_generalization import prepare_generated_case
    from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig

    _, graph, problem = prepare_generated_case(seed)
    plan = RouteOptimizer(
        problem,
        graph,
        config=SolverConfig(
            random_seed=47,
            max_time_seconds=15,
            minimize_finish_time_after_proof=False,
        ),
    ).solve()
    assert plan.certificate.status is ProofStatus.PROVEN_OPTIMAL
    assert plan.certificate.feasibility_verified and plan.certificate.scope_untruncated
    assert plan.certificate.best_bound_units == plan.total_reward_units == reward


def test_comparison_checks_proof_losses_and_cross_run_contradictions(tmp_path: Path) -> None:
    baseline, candidate = tmp_path / "base.jsonl", tmp_path / "new.jsonl"
    row = dict(
        case="pinned",
        seed=0,
        seconds=5,
        workers=4,
        config={},
        fingerprint="same",
        verified=True,
        reward=125,
        bound=125,
        status="proven_optimal",
        elapsed=0.1,
    )
    baseline.write_text(json.dumps(row))
    for reward in (124, 125):
        candidate.write_text(
            json.dumps(dict(row, status="feasible_not_proven", reward=reward, bound=150))
        )
        with pytest.raises(ValueError, match="Lower reward floor or proof rate"):
            compare([baseline], [candidate], fail_on_regression=True)
    candidate.write_text(json.dumps(dict(row, reward=126, bound=126)))
    with pytest.raises(ValueError, match="contradicts"):
        compare([baseline], [candidate])
    candidate.write_text(json.dumps(dict(row, initial=dict(config={"max_time_seconds": 1}))))
    with pytest.raises(ValueError, match="non-equivalent"):
        compare([baseline], [candidate])
    impossible = dict(row, status="proven_infeasible", reward=None, bound=None, verified=False)
    for path in (baseline, candidate):
        path.write_text(json.dumps(impossible))
    assert "Infeasible" in compare([baseline], [candidate], fail_on_regression=True)


def test_generalization_keeps_map_seeds_separate(tmp_path: Path) -> None:
    path = tmp_path / "maps.jsonl"
    row = dict(
        case="cycle",
        solver_seed=29,
        seconds=5,
        workers=4,
        config={},
        verified=True,
        reward=125,
        bound=125,
        status="proven_optimal",
        elapsed=0.1,
    )
    path.write_text(
        "\n".join(json.dumps(dict(row, input_seed=i, fingerprint=str(i))) for i in [51, 55])
    )
    table = compare([path], [path])
    assert "cycle-51" in table and "cycle-55" in table
