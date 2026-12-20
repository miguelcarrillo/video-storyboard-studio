"""Structured progress events shared by CLI JSONL output, service callbacks, and future UIs."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Callable

EventCallback = Callable[[dict[str, Any]], None]


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def build_event(event: str, message: str | None = None, **fields: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"event": event, "ts": now_iso()}
    if message is not None:
        payload["message"] = message
    payload.update(fields)
    return payload


class Reporter:
    """Human-readable logs plus optional structured events (callback and/or JSONL stdout).

    - Default CLI mode: human-readable log lines are printed to stdout; ``event()``
      calls only notify callbacks.
    - ``jsonl=True``: stdout receives one JSON object per line (human text suppressed);
      structured events are also delivered to the callback.
    """

    def __init__(self, emit: EventCallback | None = None, jsonl: bool = False, quiet: bool = False):
        self._emit = emit
        self.jsonl = jsonl
        self.quiet = quiet

    def _dispatch(self, payload: dict[str, Any]) -> None:
        if self.jsonl and not self.quiet:
            print(json.dumps(payload, ensure_ascii=False), flush=True)
        if self._emit is not None:
            self._emit(payload)

    def log(self, message: str, *, event: str = "log", **fields: Any) -> None:
        payload = build_event(event, message=message, **fields)
        if not self.jsonl and not self.quiet:
            print(message, flush=True)
        self._dispatch(payload)

    def forward(self, payload: dict[str, Any]) -> None:
        """Dispatch an already-built event payload (used when wrapping another reporter)."""
        self._dispatch(payload)

    def event(self, event: str, **fields: Any) -> None:
        self._dispatch(build_event(event, **fields))
