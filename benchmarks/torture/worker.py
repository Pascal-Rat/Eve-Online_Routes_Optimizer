"""Isolate native crashes and enforce a wall clock limit even if the solver hangs."""

import multiprocessing as mp
from collections.abc import Iterable, Iterator
from multiprocessing.connection import Connection
from traceback import format_exc

from benchmarks.torture.measurement import measure
from benchmarks.torture.scenarios import Case
from eve_courier_optimizer.optimization import SolverConfig


def _serve(channel: Connection, config: SolverConfig, extend_from: float | None) -> None:
    with channel:
        while True:
            try:
                request = channel.recv()
            except EOFError:
                return
            if request is None:
                return
            case, expected = request
            try:
                row = measure(case, config, expected, extend_from=extend_from)
            except Exception:
                row = {"status": "error", "error": format_exc()}
            channel.send(row)


def run_cases(
    cases: Iterable[Case],
    config: SolverConfig,
    previous: dict[str, str | None],
    *,
    watchdog: float,
    extend_from: float | None = None,
) -> Iterator[dict[str, object]]:
    """One warm process per run. Restart on a failed case without losing the next case."""
    pending = iter(cases)
    context = mp.get_context("spawn")
    while (case := next(pending, None)) is not None:
        parent, child = context.Pipe()
        worker = context.Process(target=_serve, args=(child, config, extend_from))
        worker.start()
        child.close()
        try:
            while case is not None:
                try:
                    parent.send((case, previous.get(case.key)))
                    if parent.poll(watchdog):
                        row = parent.recv()
                    else:
                        row = {"status": "watchdog", "error": f"worker exceeded {watchdog:g}s"}
                except (EOFError, OSError) as exc:
                    worker.join(timeout=0.1)
                    row = {"status": "crash", "error": f"{exc!r}, exit code {worker.exitcode}"}
                yield {"case": case.key, "suite": case.suite, **row}
                if "error" in row:
                    break
                case = next(pending, None)
            if case is None:
                parent.send(None)
                worker.join(timeout=2)
        finally:
            parent.close()
            if worker.is_alive():
                worker.kill()
            worker.join()
            worker.close()
