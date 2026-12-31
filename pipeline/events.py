"""Structured progress events shared by CLI JSONL output, service callbacks, and future UIs."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from typing import Any, Callable

EventCallback = Callable[[dict[str, Any]], None]

# Public --events-jsonl vocabulary. Kept in sync with pipeline/SCHEMA.md by
# tests/test_contracts.py; add new events here and in the docs table together.
EVENT_NAMES = (
    "artifacts_written",
    "bundle_cache_invalid",
    "bundle_cache_stale",
    "bundle_force_rechunk",
    "bundle_no_items",
    "bundle_pass1_completed",
    "bundle_pass1_item_done",
    "bundle_pass2_attempt",
    "bundle_pass2_completed",
    "bundle_pass2_failed",
    "bundle_plan",
    "bundle_reused",
    "bundle_unsupported_input",
    "chunk_attempt",
    "chunk_attempt_failed",
    "chunk_cache_invalid",
    "chunk_cache_stale",
    "chunk_completed",
    "chunk_force_rechunk",
    "chunk_plan",
    "chunk_reused",
    "chunk_skipped",
    "context_synced",
    "fallback_to_chunking",
    "image_cache_invalid",
    "image_cache_stale",
    "image_duplicate_skipped",
    "image_extraction_attempt",
    "image_extraction_completed",
    "image_extraction_failed",
    "image_force_rechunk",
    "image_prepare_completed",
    "image_prepare_started",
    "image_reused",
    "inbox_cancelled",
    "inbox_domain_routed",
    "inbox_failed",
    "inbox_item_completed",
    "inbox_item_failed",
    "inbox_item_planned",
    "inbox_item_skipped",
    "inbox_item_started",
    "inbox_run_completed",
    "inbox_scan_completed",
    "job_cancelled",
    "job_completed",
    "job_failed",
    "kb_note_conflict",
    "kb_note_published",
    "kb_note_unchanged",
    "kb_publish_completed",
    "kb_publish_started",
    "kb_reindex_completed",
    "kb_reindex_failed",
    "kb_reindex_skipped",
    "kb_reindex_started",
    "kb_storyboard_copied",
    "kb_storyboard_missing",
    "kb_storyboard_unchanged",
    "output_renamed",
    "prep_completed",
    "prep_reused",
    "prep_started",
    "run_cancelled",
    "run_completed",
    "run_failed",
    "run_started",
    "single_shot_attempt",
    "single_shot_completed",
    "single_shot_failed",
    "transcribe_started",
    "wiki_note_written",
    "wiki_storyboard_linked",
    "wiki_synced",
)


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
        self._lock = threading.RLock()

    def _dispatch(self, payload: dict[str, Any]) -> None:
        with self._lock:
            if self.jsonl and not self.quiet:
                print(json.dumps(payload, ensure_ascii=False), flush=True)
            if self._emit is not None:
                self._emit(payload)

    def log(self, message: str, *, event: str = "log", **fields: Any) -> None:
        payload = build_event(event, message=message, **fields)
        with self._lock:
            if not self.jsonl and not self.quiet:
                print(message, flush=True)
            self._dispatch(payload)

    def forward(self, payload: dict[str, Any]) -> None:
        """Dispatch an already-built event payload (used when wrapping another reporter)."""
        self._dispatch(payload)

    def event(self, event: str, **fields: Any) -> None:
        self._dispatch(build_event(event, **fields))


__all__ = [
    "EVENT_NAMES",
    "EventCallback",
    "Reporter",
    "build_event",
    "now_iso",
]
