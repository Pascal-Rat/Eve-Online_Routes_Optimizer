"""Trace the cost, verified reward and ceiling of each production solver phase."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from pathlib import Path

from benchmarks import report
from benchmarks.run_generalization import prepare_generated_case
from benchmarks.run_stress import CASES, prepare_case
from eve_courier_optimizer.optimization import RouteOptimizer, SolverConfig


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--cases", nargs="+", choices=CASES, default=CASES)
    source.add_argument("--input-seeds", type=int, nargs="+")
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--time-limit", type=float, default=10)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    config = SolverConfig(
        max_time_seconds=args.time_limit,
        num_workers=args.workers,
        random_seed=args.seed,
        minimize_finish_time_after_proof=False,
    )
    metadata = report.metadata(__file__) if args.output else {}
    for case in args.input_seeds or args.cases:
        if args.input_seeds:
            family, graph, problem = prepare_generated_case(case)
            label = f"{family}-{case}"
        else:
            graph, problem = prepare_case(case, seed=args.seed)
            label = case
        optimizer = RouteOptimizer(problem, graph, config=config)
        for trial in range(args.repeat):
            result = optimizer.solve()
            if args.output:
                report.emit(
                    {
                        **metadata,
                        "case": label,
                        "trial": trial,
                        "config": asdict(config),
                        "fingerprint": result.certificate.problem_sha256,
                        "status": result.certificate.status.value,
                        "steps": [asdict(step) for step in optimizer.steps],
                    },
                    args.output,
                )
                continue
            print(f"\n{label}  {result.certificate.status.value}")
            print(
                "phase               ms       reward      ceiling       states   exclusions  "
                "decision"
            )
            for step in optimizer.steps:
                print(
                    f"{step.phase:<13} {step.seconds * 1000:8.2f} {step.reward!s:>12}"
                    f" {step.ceiling!s:>12} {step.states:12} {step.exclusions:12}  {step.detail}"
                )


if __name__ == "__main__":
    main()
