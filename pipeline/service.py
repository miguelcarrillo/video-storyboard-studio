"""Headless job/service layer for Video Storyboard Studio.

Future UIs (Textual TUI, local web UI) should depend on this module and
``pipeline.events`` rather than on CLI internals. The video core lives in
``pipeline/video.py``.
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

from pipeline.bundle import run_bundle_job as run_bundle_pipeline
from pipeline.config import (
    DEFAULT_CHUNK_MODE,
    DEFAULT_CHUNK_OVERLAP_SEC,
    DEFAULT_CHUNK_SEC,
    DEFAULT_CHUNK_THRESHOLD_SEC,
    DEFAULT_DEVICE,
    DEFAULT_FILENAME_MODE,
    DEFAULT_HASH_THRESHOLD,
    DEFAULT_MAX_RETRIES,
    DEFAULT_MAX_WIDTH,
    DEFAULT_MAX_WORKERS,
    DEFAULT_OUTPUT_LANGUAGE,
    DEFAULT_SAMPLE_FPS,
    DEFAULT_SLUG_MAX_LENGTH,
    DEFAULT_WHISPER_MODEL,
    PipelineConfig,
)
from pipeline.errors import PipelineCancelled
from pipeline.events import EventCallback, build_event, now_iso
from pipeline.images import IMAGE_EXTS, make_image_record, process_image_file
from pipeline.schema import NORMALIZED_SCHEMA_VERSION, NormalizedItem, normalized_item_from_moment, normalize_item
from pipeline.video import VIDEO_EXTS, process_video

JOBS_DIR_NAME = "_jobs"


@dataclass
class VideoJobRequest:
    video_path: Path
    excluded_files: list[str] = field(default_factory=list)
    work_root: Path = Path("work")
    output_root: Path = Path("output")
    base_instructions: str = ""
    whisper_model: str = DEFAULT_WHISPER_MODEL
    device: str = DEFAULT_DEVICE
    sample_fps: float = DEFAULT_SAMPLE_FPS
    hash_threshold: int = DEFAULT_HASH_THRESHOLD
    max_width: int = DEFAULT_MAX_WIDTH
    model: str | None = None
    attach: str | None = None
    skip_prep: bool = False
    chunk_mode: str = DEFAULT_CHUNK_MODE
    chunk_threshold_sec: float = DEFAULT_CHUNK_THRESHOLD_SEC
    chunk_sec: float = DEFAULT_CHUNK_SEC
    overlap_sec: float = DEFAULT_CHUNK_OVERLAP_SEC
    max_retries: int = DEFAULT_MAX_RETRIES
    output_language: str = DEFAULT_OUTPUT_LANGUAGE
    force_rechunk: bool = False
    max_workers: int = DEFAULT_MAX_WORKERS

    @classmethod
    def from_config(
        cls,
        config: PipelineConfig,
        *,
        video_path: Path,
        excluded_files: list[str] | None = None,
        base_instructions: str = "",
    ) -> "VideoJobRequest":
        return cls(
            video_path=video_path,
            excluded_files=list(excluded_files or []),
            work_root=config.work_dir,
            output_root=config.output_dir,
            base_instructions=base_instructions,
            whisper_model=config.whisper_model,
            device=config.device,
            sample_fps=config.sample_fps,
            hash_threshold=config.hash_threshold,
            max_width=config.max_width,
            model=config.model,
            attach=config.attach,
            skip_prep=config.skip_prep,
            chunk_mode=config.chunk_mode,
            chunk_threshold_sec=config.chunk_threshold_sec,
            chunk_sec=config.chunk_sec,
            overlap_sec=config.overlap_sec,
            max_retries=config.max_retries,
            output_language=config.output_language,
            force_rechunk=config.force_rechunk,
            max_workers=config.max_workers,
        )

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
            "max_workers": self.max_workers,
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


@dataclass
class ImageJobRequest:
    image_path: Path
    work_root: Path = Path("work")
    output_root: Path = Path("output")
    base_instructions: str = ""
    output_language: str = DEFAULT_OUTPUT_LANGUAGE
    model: str | None = None
    attach: str | None = None
    max_width: int = DEFAULT_MAX_WIDTH
    max_retries: int = DEFAULT_MAX_RETRIES
    force_rechunk: bool = False
    filename_mode: str = DEFAULT_FILENAME_MODE
    slug_max_length: int = DEFAULT_SLUG_MAX_LENGTH

    @classmethod
    def from_config(
        cls,
        config: PipelineConfig,
        *,
        image_path: Path,
        base_instructions: str = "",
    ) -> "ImageJobRequest":
        return cls(
            image_path=image_path,
            work_root=config.work_dir,
            output_root=config.output_dir,
            base_instructions=base_instructions,
            output_language=config.output_language,
            model=config.model,
            attach=config.attach,
            max_width=config.max_width,
            max_retries=config.max_retries,
            force_rechunk=config.force_rechunk,
            filename_mode=config.filename_mode,
            slug_max_length=config.slug_max_length,
        )

    def summary(self) -> dict[str, Any]:
        return {
            "image_path": str(self.image_path),
            "image_stem": self.image_path.stem,
            "work_root": str(self.work_root),
            "output_root": str(self.output_root),
            "output_language": self.output_language,
            "force_rechunk": self.force_rechunk,
            "filename_mode": self.filename_mode,
            "slug_max_length": self.slug_max_length,
            "model": self.model,
        }


@dataclass
class BundleJobRequest:
    bundle_dir: Path
    bundle_name: str | None = None
    work_root: Path = Path("work")
    output_root: Path = Path("output")
    image_instructions: str = ""
    bundle_instructions: str = ""
    output_language: str = DEFAULT_OUTPUT_LANGUAGE
    model: str | None = None
    attach: str | None = None
    max_width: int = DEFAULT_MAX_WIDTH
    hash_threshold: int = DEFAULT_HASH_THRESHOLD
    max_retries: int = DEFAULT_MAX_RETRIES
    force_rechunk: bool = False
    filename_mode: str = DEFAULT_FILENAME_MODE
    slug_max_length: int = DEFAULT_SLUG_MAX_LENGTH
    max_workers: int = DEFAULT_MAX_WORKERS

    @classmethod
    def from_config(
        cls,
        config: PipelineConfig,
        *,
        bundle_dir: Path,
        bundle_name: str | None = None,
        image_instructions: str = "",
        bundle_instructions: str = "",
    ) -> "BundleJobRequest":
        return cls(
            bundle_dir=bundle_dir,
            bundle_name=bundle_name,
            work_root=config.work_dir,
            output_root=config.output_dir,
            image_instructions=image_instructions,
            bundle_instructions=bundle_instructions,
            output_language=config.output_language,
            model=config.model,
            attach=config.attach,
            max_width=config.max_width,
            hash_threshold=config.hash_threshold,
            max_retries=config.max_retries,
            force_rechunk=config.force_rechunk,
            filename_mode=config.filename_mode,
            slug_max_length=config.slug_max_length,
            max_workers=config.max_workers,
        )

    def resolved_name(self) -> str:
        return self.bundle_name or self.bundle_dir.name

    def summary(self) -> dict[str, Any]:
        return {
            "bundle_dir": str(self.bundle_dir),
            "bundle_name": self.resolved_name(),
            "work_root": str(self.work_root),
            "output_root": str(self.output_root),
            "output_language": self.output_language,
            "hash_threshold": self.hash_threshold,
            "force_rechunk": self.force_rechunk,
            "filename_mode": self.filename_mode,
            "slug_max_length": self.slug_max_length,
            "model": self.model,
        }


def list_inputs(videos_dir: Path, extensions: Iterable[str] | None = None) -> list[Path]:
    exts = {ext.lower() for ext in (extensions if extensions is not None else (VIDEO_EXTS | IMAGE_EXTS))}
    root = Path(videos_dir)
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_file() and p.suffix.lower() in exts)


def list_bundle_dirs(inputs_dir: Path) -> list[Path]:
    """Immediate subfolders containing at least one supported image."""
    root = Path(inputs_dir)
    if not root.is_dir():
        return []
    return sorted(
        p for p in root.iterdir()
        if p.is_dir() and not p.name.startswith(".") and any(
            child.is_file() and child.suffix.lower() in IMAGE_EXTS for child in p.rglob("*")
        )
    )


def list_prepared_work(work_root: Path) -> list[Path]:
    """Folders under work_root (kind-namespaced or legacy) with transcript.json ready."""
    root = Path(work_root)
    if not root.is_dir():
        return []
    found: list[Path] = []
    videos_dir = root / "videos"
    if videos_dir.is_dir():
        found.extend(
            p for p in videos_dir.iterdir()
            if p.is_dir() and not p.name.startswith(".") and (p / "transcript.json").exists()
        )
    found.extend(
        p for p in root.iterdir()
        if p.is_dir()
        and not p.name.startswith(("_", "."))
        and p.name not in {"videos", "images", "bundles"}
        and (p / "transcript.json").exists()
    )
    return sorted(found)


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


def _run_tracked_job(
    *,
    work_root: Path,
    job_id: str,
    kind: str,
    source_file: str,
    source_stem: str,
    request_summary: dict[str, Any],
    emit: EventCallback | None,
    cancel_event: threading.Event | None,
    events_jsonl: bool,
    run_fn: Any,
) -> dict[str, Any]:
    events_path = job_events_path(work_root, job_id)
    events_path.parent.mkdir(parents=True, exist_ok=True)
    events_path.write_text("", encoding="utf-8")

    state: dict[str, Any] = {
        "job_id": job_id,
        "kind": kind,
        "status": "queued",
        "source_file": source_file,
        "source_stem": source_stem,
        "video_file": source_file,
        "video_stem": source_stem,
        "request": request_summary,
        "created_at": now_iso(),
        "started_at": None,
        "finished_at": None,
        "output_html": None,
        "md_path": None,
        "storyboard_path": None,
        "trajectory_path": None,
        "moments": None,
        "items": None,
        "error": None,
    }
    save_job_state(work_root, state)

    def append_event(event: dict[str, Any]) -> None:
        with events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        if emit is not None:
            emit(event)

    state["status"] = "running"
    state["started_at"] = now_iso()
    save_job_state(work_root, state)

    try:
        result = run_fn(append_event)
    except PipelineCancelled as exc:
        state.update(status="cancelled", finished_at=now_iso(), error=str(exc) or "Cancelled")
        save_job_state(work_root, state)
        cancelled_event = build_event("job_cancelled", job_id=job_id, status="cancelled", kind=kind, error=state["error"])
        append_event(cancelled_event)
        if events_jsonl:
            print(json.dumps(cancelled_event, ensure_ascii=False), flush=True)
        raise
    except Exception as exc:
        state.update(status="failed", finished_at=now_iso(), error=str(exc))
        save_job_state(work_root, state)
        failed_event = build_event("job_failed", job_id=job_id, status="failed", kind=kind, error=str(exc))
        append_event(failed_event)
        if events_jsonl:
            print(json.dumps(failed_event, ensure_ascii=False), flush=True)
        raise

    trajectory_path = result.get("trajectory_path")
    if not trajectory_path and result.get("work_dir"):
        candidate = Path(result["work_dir"]) / "trajectory.json"
        trajectory_path = str(candidate) if candidate.exists() else None
    state.update(
        status="completed",
        finished_at=now_iso(),
        output_html=result.get("html_path"),
        md_path=result.get("md_path"),
        storyboard_path=result.get("storyboard_path") or result.get("bundle_json_path"),
        trajectory_path=trajectory_path,
        moments=result.get("moments"),
        items=result.get("items"),
    )
    save_job_state(work_root, state)
    completed_event = build_event(
        "job_completed",
        job_id=job_id,
        status="completed",
        kind=kind,
        output_html=state["output_html"],
        md_path=state["md_path"],
        moments=state["moments"],
        items=state["items"],
    )
    append_event(completed_event)
    if events_jsonl:
        print(json.dumps(completed_event, ensure_ascii=False), flush=True)
    return {**result, "job_id": job_id}


def run_job(
    request: VideoJobRequest,
    *,
    job_id: str | None = None,
    emit: EventCallback | None = None,
    cancel_event: threading.Event | None = None,
    events_jsonl: bool = False,
    quiet: bool = False,
) -> dict[str, Any]:
    """Run one video job synchronously while persisting state/events under work/_jobs/."""
    job_id = job_id or new_job_id(request.video_path.stem)

    def run_fn(append_event: EventCallback) -> dict[str, Any]:
        return process_video(
            **request.process_kwargs(),
            emit=append_event,
            cancel_event=cancel_event,
            events_jsonl=events_jsonl,
            quiet=quiet,
        )

    return _run_tracked_job(
        work_root=request.work_root,
        job_id=job_id,
        kind="video_storyboard",
        source_file=str(request.video_path),
        source_stem=request.video_path.stem,
        request_summary=request.summary(),
        emit=emit,
        cancel_event=cancel_event,
        events_jsonl=events_jsonl,
        run_fn=run_fn,
    )


def run_image_job(
    request: ImageJobRequest,
    *,
    job_id: str | None = None,
    emit: EventCallback | None = None,
    cancel_event: threading.Event | None = None,
    events_jsonl: bool = False,
    quiet: bool = False,
) -> dict[str, Any]:
    """Run one standalone image job while persisting state/events under work/_jobs/."""
    job_id = job_id or new_job_id(request.image_path.stem)

    def run_fn(append_event: EventCallback) -> dict[str, Any]:
        record = make_image_record(request.image_path)
        return process_image_file(
            record,
            work_root=request.work_root,
            output_root=request.output_root,
            base_instructions=request.base_instructions,
            output_language=request.output_language,
            model=request.model,
            attach=request.attach,
            max_width=request.max_width,
            max_retries=request.max_retries,
            force_rechunk=request.force_rechunk,
            filename_mode=request.filename_mode,
            slug_max_length=request.slug_max_length,
            emit=append_event,
            events_jsonl=events_jsonl,
            cancel_event=cancel_event,
            quiet=quiet,
        )

    return _run_tracked_job(
        work_root=request.work_root,
        job_id=job_id,
        kind="image_note",
        source_file=str(request.image_path),
        source_stem=request.image_path.stem,
        request_summary=request.summary(),
        emit=emit,
        cancel_event=cancel_event,
        events_jsonl=events_jsonl,
        run_fn=run_fn,
    )


def run_bundle_job(
    request: BundleJobRequest,
    *,
    job_id: str | None = None,
    emit: EventCallback | None = None,
    cancel_event: threading.Event | None = None,
    events_jsonl: bool = False,
    quiet: bool = False,
) -> dict[str, Any]:
    """Run one image-folder bundle job while persisting state/events under work/_jobs/."""
    name = request.resolved_name()
    job_id = job_id or new_job_id(name)

    def run_fn(append_event: EventCallback) -> dict[str, Any]:
        return run_bundle_pipeline(
            request.bundle_dir,
            bundle_name=name,
            work_root=request.work_root,
            output_root=request.output_root,
            image_instructions=request.image_instructions,
            bundle_instructions=request.bundle_instructions,
            output_language=request.output_language,
            model=request.model,
            attach=request.attach,
            max_width=request.max_width,
            hash_threshold=request.hash_threshold,
            max_retries=request.max_retries,
            force_rechunk=request.force_rechunk,
            filename_mode=request.filename_mode,
            slug_max_length=request.slug_max_length,
            max_workers=request.max_workers,
            emit=append_event,
            events_jsonl=events_jsonl,
            cancel_event=cancel_event,
            quiet=quiet,
        )

    return _run_tracked_job(
        work_root=request.work_root,
        job_id=job_id,
        kind="image_bundle",
        source_file=str(request.bundle_dir),
        source_stem=name,
        request_summary=request.summary(),
        emit=emit,
        cancel_event=cancel_event,
        events_jsonl=events_jsonl,
        run_fn=run_fn,
    )


__all__ = [
    "BundleJobRequest",
    "ImageJobRequest",
    "JOBS_DIR_NAME",
    "NORMALIZED_SCHEMA_VERSION",
    "NormalizedItem",
    "VideoJobRequest",
    "job_events",
    "job_events_path",
    "job_state_path",
    "jobs_dir",
    "list_bundle_dirs",
    "list_inputs",
    "list_jobs",
    "list_prepared_work",
    "load_job_state",
    "new_job_id",
    "normalize_item",
    "normalized_item_from_moment",
    "run_bundle_job",
    "run_image_job",
    "run_job",
    "save_job_state",
]
