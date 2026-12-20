"""Headless job/service layer for Video Storyboard Studio.

Future UIs (Textual TUI, local web UI) should depend on this module and
``pipeline.events`` rather than on CLI internals. The core pipeline remains in
``build_storyboard.py`` for backwards compatibility.
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

import build_storyboard as core
from pipeline.events import EventCallback, build_event, now_iso
from pipeline.schema import NORMALIZED_SCHEMA_VERSION, NormalizedItem, normalized_item_from_moment, normalize_item

JOBS_DIR_NAME = "_jobs"


@dataclass
class VideoJobRequest:
    video_path: Path
    excluded_files: list[str] = field(default_factory=list)
    work_root: Path = Path("work")
    output_root: Path = Path("output")
    base_instructions: str = ""
    whisper_model: str = "base"
    device: str = "cpu"
    sample_fps: float = 1.0
    hash_threshold: int = 5
    max_width: int = 1280
    model: str | None = None
    attach: str | None = None
    skip_prep: bool = False
    chunk_mode: str = "auto"
    chunk_threshold_sec: float = 900.0
    chunk_sec: float = 600.0
    overlap_sec: float = 20.0
    max_retries: int = 2
    output_language: str = "en"
    force_rechunk: bool = False

    def process_kwargs(self) -> dict[str, Any]:
        return {
            "video_path": self.video_path,
            "excluded_files": list(self.excluded_files),
            "work_root": self.work_root,
            "output_root": self.output_root,
            "base_instructions": self.base_instructions,
            "whisper_model": self.whisper_model,
            "device": self.device,
            "sample_fps": self.sample_fps,
            "hash_threshold": self.hash_threshold,
            "max_width": self.max_width,
            "model": self.model,
            "attach": self.attach,
            "skip_prep": self.skip_prep,
            "chunk_mode": self.chunk_mode,
            "chunk_threshold_sec": self.chunk_threshold_sec,
            "chunk_sec": self.chunk_sec,
            "overlap_sec": self.overlap_sec,
            "max_retries": self.max_retries,
            "output_language": self.output_language,
            "force_rechunk": self.force_rechunk,
        }

    def summary(self) -> dict[str, Any]:
        return {
            "video_path": str(self.video_path),
            "video_stem": self.video_path.stem,
            "work_root": str(self.work_root),
            "output_root": str(self.output_root),
            "skip_prep": self.skip_prep,
            "chunk_mode": self.chunk_mode,
            "output_language": self.output_language,
            "force_rechunk": self.force_rechunk,
            "model": self.model,
        }


def list_inputs(videos_dir: Path, extensions: Iterable[str] | None = None) -> list[Path]:
    exts = {ext.lower() for ext in (extensions if extensions is not None else core.VIDEO_EXTS)}
    root = Path(videos_dir)
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_file() and p.suffix.lower() in exts)


def list_prepared_work(work_root: Path) -> list[Path]:
    """Folders under work_root that have a transcript.json ready for synthesis."""
    root = Path(work_root)
    if not root.is_dir():
        return []
    return sorted(
        p for p in root.iterdir()
        if p.is_dir() and not p.name.startswith("_") and (p / "transcript.json").exists()
    )


def jobs_dir(work_root: Path) -> Path:
    return Path(work_root) / JOBS_DIR_NAME


def new_job_id(video_stem: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", video_stem).strip("-").lower()[:40] or "video"
    return f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{slug}-{uuid.uuid4().hex[:6]}"


def job_state_path(work_root: Path, job_id: str) -> Path:
    return jobs_dir(work_root) / f"{job_id}.json"


def job_events_path(work_root: Path, job_id: str) -> Path:
    return jobs_dir(work_root) / f"{job_id}.events.jsonl"


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def save_job_state(work_root: Path, state: dict[str, Any]) -> None:
    _write_json_atomic(job_state_path(work_root, str(state["job_id"])), state)


def load_job_state(work_root: Path, job_id: str) -> dict[str, Any]:
    path = job_state_path(work_root, job_id)
    return json.loads(path.read_text(encoding="utf-8"))


def job_status(work_root: Path, job_id: str) -> dict[str, Any]:
    return load_job_state(work_root, job_id)


def list_jobs(work_root: Path) -> list[dict[str, Any]]:
    root = jobs_dir(work_root)
    if not root.is_dir():
        return []
    jobs: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.json")):
        try:
            jobs.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    return jobs


def job_events(work_root: Path, job_id: str) -> list[dict[str, Any]]:
    path = job_events_path(work_root, job_id)
    if not path.exists():
        return []
    events: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            events.append(value)
    return events


def run_job(
    request: VideoJobRequest,
    *,
    job_id: str | None = None,
    emit: EventCallback | None = None,
    cancel_event: threading.Event | None = None,
    events_jsonl: bool = False,
) -> dict[str, Any]:
    """Run one video job synchronously while persisting state/events under work/_jobs/."""
    job_id = job_id or new_job_id(request.video_path.stem)
    events_path = job_events_path(request.work_root, job_id)
    events_path.parent.mkdir(parents=True, exist_ok=True)
    events_path.write_text("", encoding="utf-8")

    state: dict[str, Any] = {
        "job_id": job_id,
        "status": "queued",
        "video_file": str(request.video_path),
        "video_stem": request.video_path.stem,
        "request": request.summary(),
        "created_at": now_iso(),
        "started_at": None,
        "finished_at": None,
        "output_html": None,
        "storyboard_path": None,
        "trajectory_path": None,
        "moments": None,
        "error": None,
    }
    save_job_state(request.work_root, state)

    def append_event(event: dict[str, Any]) -> None:
        with events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        if emit is not None:
            emit(event)

    state["status"] = "running"
    state["started_at"] = now_iso()
    save_job_state(request.work_root, state)

    try:
        result = core.process_video(
            **request.process_kwargs(),
            emit=append_event,
            cancel_event=cancel_event,
            events_jsonl=events_jsonl,
        )
    except core.PipelineCancelled as exc:
        state.update(status="cancelled", finished_at=now_iso(), error=str(exc) or "Cancelled")
        save_job_state(request.work_root, state)
        cancelled_event = build_event("job_cancelled", job_id=job_id, status="cancelled", error=state["error"])
        append_event(cancelled_event)
        if events_jsonl:
            print(json.dumps(cancelled_event, ensure_ascii=False), flush=True)
        raise
    except Exception as exc:
        state.update(status="failed", finished_at=now_iso(), error=str(exc))
        save_job_state(request.work_root, state)
        failed_event = build_event("job_failed", job_id=job_id, status="failed", error=str(exc))
        append_event(failed_event)
        if events_jsonl:
            print(json.dumps(failed_event, ensure_ascii=False), flush=True)
        raise

    state.update(
        status="completed",
        finished_at=now_iso(),
        output_html=result.get("html_path"),
        storyboard_path=result.get("storyboard_path"),
        trajectory_path=result.get("trajectory_path"),
        moments=result.get("moments"),
    )
    save_job_state(request.work_root, state)
    completed_event = build_event(
        "job_completed",
        job_id=job_id,
        status="completed",
        output_html=state["output_html"],
        moments=state["moments"],
    )
    append_event(completed_event)
    if events_jsonl:
        print(json.dumps(completed_event, ensure_ascii=False), flush=True)
    return {**result, "job_id": job_id}


def run_video(request: VideoJobRequest, **kwargs: Any) -> dict[str, Any]:
    """Alias for run_job (single-video request)."""
    return run_job(request, **kwargs)


__all__ = [
    "JOBS_DIR_NAME",
    "NORMALIZED_SCHEMA_VERSION",
    "NormalizedItem",
    "VideoJobRequest",
    "job_events",
    "job_events_path",
    "job_state_path",
    "job_status",
    "jobs_dir",
    "list_inputs",
    "list_jobs",
    "list_prepared_work",
    "load_job_state",
    "new_job_id",
    "normalize_item",
    "normalized_item_from_moment",
    "run_job",
    "run_video",
    "save_job_state",
]
