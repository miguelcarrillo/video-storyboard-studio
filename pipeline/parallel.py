"""Bounded ordered parallelism for independent pipeline work units."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable, TypeVar

from pipeline.config import DEFAULT_MAX_WORKERS
from pipeline.errors import check_cancelled

T = TypeVar("T")
R = TypeVar("R")


def run_ordered(
    items: Iterable[T],
    fn: Callable[[T], R],
    *,
    max_workers: int = DEFAULT_MAX_WORKERS,
    cancel_event: threading.Event | None = None,
) -> list[R]:
    """Run ``fn`` over independent items with a bounded pool, preserving input order.

    Results are returned in the same order as ``items`` regardless of completion
    order. Cancellation stops new work between items, and the first failure
    cancels queued futures before propagating.
    """
    work = list(items)
    if not work:
        return []
    workers = max(1, int(max_workers or 1))
    if workers == 1 or len(work) == 1:
        results: list[R] = []
        for item in work:
            check_cancelled(cancel_event, "before parallel task")
            results.append(fn(item))
        return results

    with ThreadPoolExecutor(max_workers=min(workers, len(work))) as pool:
        futures = [pool.submit(fn, item) for item in work]
        try:
            results = []
            for future in futures:
                check_cancelled(cancel_event, "before collecting result")
                results.append(future.result())
            return results
        except BaseException:
            for future in futures:
                future.cancel()
            raise


__all__ = ["run_ordered"]
