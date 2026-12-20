"""Shared pipeline exceptions and cooperative cancellation helpers."""

from __future__ import annotations

import threading


class PipelineCancelled(RuntimeError):
    """Raised when a running job is cancelled between pipeline steps."""


def check_cancelled(cancel_event: threading.Event | None, stage: str = "") -> None:
    if cancel_event is not None and cancel_event.is_set():
        suffix = f" ({stage})" if stage else ""
        raise PipelineCancelled(f"Pipeline cancelled{suffix}.")
