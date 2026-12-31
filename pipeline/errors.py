"""Shared pipeline exceptions, error taxonomy and cooperative cancellation helpers.

Error taxonomy:
- ``FatalError`` / ``FileNotFoundError`` / ``PipelineCancelled`` / unknown
  programming errors (TypeError, KeyError, …) are never retried.
- ``RetryableError`` (including ``OpenCodeError`` / ``OpenCodeTimeoutError``)
  is a transient failure worth another attempt.
- ``ValidationRepairError`` means the model returned invalid JSON or failed
  schema validation; retry with the previous error fed back to the prompt.
"""

from __future__ import annotations

import threading


class PipelineError(RuntimeError):
    """Base class for pipeline failures."""


class PipelineCancelled(PipelineError):
    """Raised when a running job is cancelled between pipeline steps."""


class FatalError(PipelineError):
    """Unrecoverable configuration/programming error; never retried."""


class RetryableError(PipelineError):
    """Transient failure that a bounded retry may fix."""


class OpenCodeError(RetryableError):
    """``opencode run`` exited with a non-zero status."""


class OpenCodeTimeoutError(OpenCodeError):
    """``opencode run`` exceeded its timeout and was terminated."""


class ValidationRepairError(ValueError):
    """Model output failed JSON parsing or schema validation; repair and retry."""


def is_retryable(exc: BaseException) -> bool:
    """True only for taxonomy errors that are worth another LLM attempt."""
    return isinstance(exc, (RetryableError, ValidationRepairError))


def check_cancelled(cancel_event: threading.Event | None, stage: str = "") -> None:
    if cancel_event is not None and cancel_event.is_set():
        suffix = f" ({stage})" if stage else ""
        raise PipelineCancelled(f"Pipeline cancelled{suffix}.")


__all__ = [
    "FatalError",
    "OpenCodeError",
    "OpenCodeTimeoutError",
    "PipelineCancelled",
    "PipelineError",
    "RetryableError",
    "ValidationRepairError",
    "check_cancelled",
    "is_retryable",
]
