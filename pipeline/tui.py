"""Textual TUI v0.1 for Video Storyboard Studio.

A thin local front end over ``pipeline.service`` + ``pipeline.events``:
- Run/New Job screen for video storyboards, standalone image notes, and image bundles
- Jobs queue table with active-job progress and cancellation
- Live structured event log
- Outputs browser (HTML/Markdown) with open-in-default-app action
- Settings form mirroring the main CLI flags

No pipeline logic lives here; the TUI only builds requests and launches service jobs.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from rich.markup import escape as escape_markup
from textual.app import App, ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    ProgressBar,
    RichLog,
    Select,
    Static,
    Switch,
    TabbedContent,
    TabPane,
)

from pipeline import service as jobs
from pipeline.errors import PipelineCancelled

JOB_TYPE_OPTIONS = [
    ("Video storyboard (.mp4)", "video"),
    ("Single image note (.png/.jpg/...)", "image"),
    ("Image bundle folder (images -> one guide)", "bundle"),
]
JOB_KIND_LABELS = {
    "video": "Video storyboard",
    "image": "Image note",
    "bundle": "Image bundle",
}
SERVICE_KIND_TO_JOB_TYPE = {
    "video_storyboard": "video",
    "image_note": "image",
    "image_bundle": "bundle",
}


def open_path(path: Path) -> bool:
    """Open a file/folder with the OS default application."""
    target = Path(path)
    if not target.exists():
        return False
    try:
        if os.name == "nt":
            os.startfile(str(target))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target)])
        return True
    except Exception:
        try:
            return bool(webbrowser.open(target.resolve().as_uri()))
        except Exception:
            return False


class StoryboardTUI(App[None]):
    """Textual TUI v0.1."""

    TITLE = "Video Storyboard Studio"
    SUB_TITLE = "TUI v0.1 — video, image & bundle jobs"
    BINDINGS = [("ctrl+q", "quit", "Quit")]

    CSS = """
    Screen { layout: vertical; }
    TabbedContent { height: 1fr; }
    TabPane { height: 1fr; padding: 1 2; }
    VerticalScroll { height: 1fr; }
    .section-title { text-style: bold; margin: 1 0 0 0; color: $accent; }
    .field-label { margin: 1 0 0 0; color: $text-muted; }
    .button-row { height: auto; margin: 1 0; }
    #run-message { margin: 1 0 0 0; height: auto; }
    #run-queue-status { margin: 1 0 0 0; height: auto; color: $text-muted; }
    #active-progress { margin: 1 0 0 0; }
    #active-status { margin: 0 0 1 0; height: auto; }
    #jobs-table { height: 1fr; }
    #outputs-table { height: 1fr; }
    #outputs-dir-label { margin: 0 0 1 0; color: $text-muted; height: auto; }
    #event-log { height: 1fr; border: round $primary; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._jobs_order: list[str] = []
        self._output_files: list[Path] = []
        self._queue: deque[tuple[str, str, Any]] = deque()
        self._queue_lock = threading.Lock()
        self._worker_alive = False
        self._worker_thread: threading.Thread | None = None
        self._active_job_id: str | None = None
        self._active_cancel_event: threading.Event | None = None
        self._tui_stopping = False

    # ---------- layout ----------

    @staticmethod
    def _labelled(label: str, widget: Any) -> Iterator[Any]:
        yield Label(label, classes="field-label")
        yield widget

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with TabbedContent(id="tabs"):
            with TabPane("Run", id="tab-run"):
                with VerticalScroll(id="run-scroll"):
                    yield Label("New Job", classes="section-title")
                    yield from self._labelled(
                        "Job type",
                        Select(JOB_TYPE_OPTIONS, value="video", allow_blank=False, id="job-type"),
                    )
                    yield from self._labelled(
                        "Input path (video/image file, or folder for an image bundle)",
                        Input(placeholder=r"C:\path\to\video.mp4  or  C:\path\to\screenshots\topic", id="input-path"),
                    )
                    with Horizontal(classes="button-row"):
                        yield Button("Add to Queue", id="add-queue", variant="primary")
                        yield Button("Clear Input", id="clear-input")
                    yield Static("", id="run-message")
                    yield Static("Queue: idle", id="run-queue-status")
                    yield Static(
                        "Jobs run sequentially using the settings in the Settings tab. "
                        "Outputs appear in the Outputs tab and in work/_jobs/.",
                        classes="field-label",
                    )
            with TabPane("Jobs", id="tab-jobs"):
                yield ProgressBar(total=100, show_eta=False, id="active-progress")
                yield Static("No active job", id="active-status")
                yield DataTable(id="jobs-table", cursor_type="row", zebra_stripes=True)
                with Horizontal(classes="button-row"):
                    yield Button("Cancel Active Job", id="cancel-job", variant="error", disabled=True)
                    yield Button("Open Selected Output", id="open-job-output")
                    yield Button("Refresh Jobs", id="refresh-jobs")
            with TabPane("Events", id="tab-events"):
                yield RichLog(id="event-log", markup=True, wrap=True, highlight=False, max_lines=3000)
                with Horizontal(classes="button-row"):
                    yield Button("Clear Event Log", id="clear-events")
            with TabPane("Outputs", id="tab-outputs"):
                yield Static("Output directory: output", id="outputs-dir-label")
                yield DataTable(id="outputs-table", cursor_type="row", zebra_stripes=True)
                with Horizontal(classes="button-row"):
                    yield Button("Refresh Outputs", id="refresh-outputs")
                    yield Button("Open Selected Output", id="open-output")
            with TabPane("Settings", id="tab-settings"):
                with VerticalScroll(id="settings-scroll"):
                    yield Label("Paths & Prompts", classes="section-title")
                    yield from self._labelled("Work directory", Input(value="work", id="work-dir"))
                    yield from self._labelled("Output directory", Input(value="output", id="output-dir"))
                    yield from self._labelled("Excluded directory (video)", Input(value="excluded", id="excluded-dir"))
                    yield from self._labelled("Video prompt file", Input(value="prompts/agent_final.md", id="video-prompt"))
                    yield from self._labelled("Image prompt file (also bundle pass 1)", Input(value="prompts/screenshot_final.md", id="image-prompt"))
                    yield from self._labelled("Bundle prompt file (pass 2)", Input(value="prompts/bundle_final.md", id="bundle-prompt"))

                    yield Label("OpenCode & Output", classes="section-title")
                    yield from self._labelled(
                        "Output language",
                        Select([("English", "en"), ("Spanish", "es")], value="en", allow_blank=False, id="output-language"),
                    )
                    yield from self._labelled("Model override (optional)", Input(placeholder="provider/model", id="model"))
                    yield from self._labelled("OpenCode server URL (optional)", Input(placeholder="http://127.0.0.1:4096", id="attach"))
                    yield from self._labelled("Max width (px)", Input(value="1280", id="max-width"))
                    yield from self._labelled("pHash threshold (frames/images)", Input(value="5", id="hash-threshold"))
                    yield from self._labelled("Max retries per request", Input(value="2", id="max-retries"))
                    yield from self._labelled("Force rechunk / reanalyze (ignore caches)", Switch(value=False, id="force-rechunk"))
                    yield from self._labelled(
                        "Filename mode (image notes / bundles)",
                        Select([("Content title slug", "content"), ("Source stem", "source")], value="content", allow_blank=False, id="filename-mode"),
                    )
                    yield from self._labelled("Slug max length", Input(value="80", id="slug-max-length"))

                    yield Label("Video Settings", classes="section-title")
                    yield from self._labelled("Whisper model", Input(value="base", id="whisper-model"))
                    yield from self._labelled(
                        "Device",
                        Select([("CPU", "cpu"), ("CUDA", "cuda")], value="cpu", allow_blank=False, id="device"),
                    )
                    yield from self._labelled("Sample FPS", Input(value="1.0", id="sample-fps"))
                    yield from self._labelled(
                        "Chunk mode",
                        Select([("auto", "auto"), ("on", "on"), ("off", "off")], value="auto", allow_blank=False, id="chunk-mode"),
                    )
                    yield from self._labelled("Chunk threshold (seconds, auto)", Input(value="900", id="chunk-threshold-seconds"))
                    yield from self._labelled("Chunk length (seconds)", Input(value="600", id="chunk-seconds"))
                    yield from self._labelled("Chunk overlap (seconds)", Input(value="20", id="chunk-overlap-seconds"))
                    yield from self._labelled("Skip prep (reuse transcript/frames)", Switch(value=False, id="skip-prep"))

                    with Horizontal(classes="button-row"):
                        yield Button("Apply & Refresh Tables", id="apply-settings", variant="primary")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#jobs-table", DataTable).add_columns(
            "Job ID", "Type", "Source", "Status", "Progress", "Output"
        )
        self.query_one("#outputs-table", DataTable).add_columns(
            "File", "Format", "Size", "Modified"
        )
        self.query_one("#active-progress", ProgressBar).update(total=100, progress=0)
        self._refresh_jobs_table(reload_persisted=True)
        self._refresh_outputs_table()
        self._update_queue_message()

    def on_unmount(self) -> None:
        self._tui_stopping = True
        if self._active_cancel_event is not None:
            self._active_cancel_event.set()

    # ---------- settings helpers ----------

    def _value(self, widget_id: str) -> str:
        return str(self.query_one(f"#{widget_id}", Input).value).strip()

    def _select_value(self, widget_id: str) -> str:
        value = self.query_one(f"#{widget_id}", Select).value
        return str(value)

    def _switch(self, widget_id: str) -> bool:
        return bool(self.query_one(f"#{widget_id}", Switch).value)

    def _int_field(self, widget_id: str, label: str, minimum: int | None = None) -> int:
        raw = self._value(widget_id)
        try:
            value = int(raw)
        except ValueError as exc:
            raise ValueError(f"{label} must be an integer (got {raw!r}).") from exc
        if minimum is not None and value < minimum:
            raise ValueError(f"{label} must be >= {minimum}.")
        return value

    def _float_field(self, widget_id: str, label: str, minimum: float | None = None) -> float:
        raw = self._value(widget_id)
        try:
            value = float(raw)
        except ValueError as exc:
            raise ValueError(f"{label} must be a number (got {raw!r}).") from exc
        if minimum is not None and value < minimum:
            raise ValueError(f"{label} must be >= {minimum}.")
        return value

    def _read_prompt(self, path_value: str, label: str) -> str:
        path = Path(path_value).expanduser()
        if not path.is_file():
            raise ValueError(f"{label} not found: {path}")
        return path.read_text(encoding="utf-8")

    def _build_request_from_form(self) -> tuple[str, Any, str, str]:
        job_type = self._select_value("job-type")
        raw_input = self._value("input-path")
        if not raw_input:
            raise ValueError("Input path is required.")
        input_path = Path(raw_input).expanduser()
        work_root = Path(self._value("work-dir") or "work")
        output_root = Path(self._value("output-dir") or "output")
        output_language = self._select_value("output-language")
        model = self._value("model") or None
        attach = self._value("attach") or None
        max_width = self._int_field("max-width", "Max width", 1)
        hash_threshold = self._int_field("hash-threshold", "pHash threshold", 0)
        max_retries = self._int_field("max-retries", "Max retries", 0)
        force_rechunk = self._switch("force-rechunk")
        filename_mode = self._select_value("filename-mode")
        slug_max_length = self._int_field("slug-max-length", "Slug max length", 1)

        if job_type == "video":
            if not input_path.is_file():
                raise ValueError(f"Video file not found: {input_path}")
            base_instructions = self._read_prompt(self._value("video-prompt"), "Video prompt file")
            excluded_dir = Path(self._value("excluded-dir") or "excluded").expanduser()
            excluded_files = (
                sorted(p.name for p in excluded_dir.iterdir() if p.is_file())
                if excluded_dir.is_dir() else []
            )
            request = jobs.VideoJobRequest(
                video_path=input_path,
                excluded_files=excluded_files,
                work_root=work_root,
                output_root=output_root,
                base_instructions=base_instructions,
                whisper_model=self._value("whisper-model") or "base",
                device=self._select_value("device"),
                sample_fps=self._float_field("sample-fps", "Sample FPS", 0.01),
                hash_threshold=hash_threshold,
                max_width=max_width,
                model=model,
                attach=attach,
                skip_prep=self._switch("skip-prep"),
                chunk_mode=self._select_value("chunk-mode"),
                chunk_threshold_sec=self._float_field("chunk-threshold-seconds", "Chunk threshold", 1.0),
                chunk_sec=self._float_field("chunk-seconds", "Chunk length", 1.0),
                overlap_sec=self._float_field("chunk-overlap-seconds", "Chunk overlap", 0.0),
                max_retries=max_retries,
                output_language=output_language,
                force_rechunk=force_rechunk,
            )
            return "video", request, str(input_path), input_path.stem

        if job_type == "image":
            if not input_path.is_file():
                raise ValueError(f"Image file not found: {input_path}")
            base_instructions = self._read_prompt(self._value("image-prompt"), "Image prompt file")
            request = jobs.ImageJobRequest(
                image_path=input_path,
                work_root=work_root,
                output_root=output_root,
                base_instructions=base_instructions,
                output_language=output_language,
                model=model,
                attach=attach,
                max_width=max_width,
                max_retries=max_retries,
                force_rechunk=force_rechunk,
                filename_mode=filename_mode,
                slug_max_length=slug_max_length,
            )
            return "image", request, str(input_path), input_path.stem

        if job_type == "bundle":
            if not input_path.is_dir():
                raise ValueError(f"Bundle folder not found: {input_path}")
            image_instructions = self._read_prompt(self._value("image-prompt"), "Image prompt file")
            bundle_instructions = self._read_prompt(self._value("bundle-prompt"), "Bundle prompt file")
            request = jobs.BundleJobRequest(
                bundle_dir=input_path,
                bundle_name=None,
                work_root=work_root,
                output_root=output_root,
                image_instructions=image_instructions,
                bundle_instructions=bundle_instructions,
                output_language=output_language,
                model=model,
                attach=attach,
                max_width=max_width,
                hash_threshold=hash_threshold,
                max_retries=max_retries,
                force_rechunk=force_rechunk,
                filename_mode=filename_mode,
                slug_max_length=slug_max_length,
            )
            return "bundle", request, str(input_path), input_path.name

        raise ValueError(f"Unknown job type: {job_type!r}")

    # ---------- job queue worker ----------

    def _set_run_message(self, text: str) -> None:
        try:
            self.query_one("#run-message", Static).update(text)
        except Exception:
            pass

    def _update_queue_message(self) -> None:
        with self._queue_lock:
            queued = len(self._queue)
            alive = self._worker_alive
        active = self._active_job_id
        if active:
            text = f"Queue: {queued} waiting | active: {active}"
        elif alive:
            text = f"Queue: {queued} waiting | worker starting"
        else:
            text = "Queue: idle"
        try:
            self.query_one("#run-queue-status", Static).update(text)
        except Exception:
            pass

    def _call_ui(self, callback: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return self.call_from_thread(callback, *args, **kwargs)
        except Exception:
            return None

    def _enqueue_form_job(self) -> None:
        try:
            job_type, request, source_display, stem = self._build_request_from_form()
        except Exception as exc:
            self._set_run_message(f"Error: {exc}")
            return
        job_id = jobs.new_job_id(stem)
        self._jobs[job_id] = {
            "job_id": job_id,
            "job_type": job_type,
            "kind": JOB_KIND_LABELS.get(job_type, job_type),
            "source": source_display,
            "status": "queued",
            "progress": 0,
            "output": None,
            "error": None,
            "_chunk_total": 0,
            "_chunk_done": 0,
            "_bundle_kept": 0,
            "_bundle_done": 0,
        }
        self._refresh_jobs_table()
        with self._queue_lock:
            self._queue.append((job_id, job_type, request))
            start_worker = not self._worker_alive
            if start_worker:
                self._worker_alive = True
        self._update_queue_message()
        self._set_run_message(f"Queued {job_id} ({JOB_KIND_LABELS.get(job_type, job_type)}): {source_display}")
        if start_worker:
            thread = threading.Thread(target=self._queue_worker, name="storyboard-tui-worker", daemon=True)
            self._worker_thread = thread
            thread.start()

    def _queue_worker(self) -> None:
        while True:
            queue_empty = False
            with self._queue_lock:
                if self._tui_stopping:
                    self._worker_alive = False
                    return
                if not self._queue:
                    self._worker_alive = False
                    queue_empty = True
                else:
                    job_id, job_type, request = self._queue.popleft()
            if queue_empty:
                self._call_ui(self._update_queue_message)
                return
            self._process_job(job_id, job_type, request)

    def _process_job(self, job_id: str, job_type: str, request: Any) -> None:
        cancel_event = threading.Event()
        self._call_ui(self._job_started, job_id, cancel_event)
        self._call_ui(self._update_queue_message)

        def on_event(event: dict[str, Any]) -> None:
            self._call_ui(self._on_job_event, job_id, event)

        try:
            if job_type == "video":
                result = jobs.run_job(
                    request, job_id=job_id, emit=on_event, cancel_event=cancel_event,
                    events_jsonl=False, quiet=True,
                )
            elif job_type == "image":
                result = jobs.run_image_job(
                    request, job_id=job_id, emit=on_event, cancel_event=cancel_event,
                    events_jsonl=False, quiet=True,
                )
            else:
                result = jobs.run_bundle_job(
                    request, job_id=job_id, emit=on_event, cancel_event=cancel_event,
                    events_jsonl=False, quiet=True,
                )
        except PipelineCancelled as exc:
            self._call_ui(self._job_finished, job_id, "cancelled", None, str(exc) or "Cancelled")
        except Exception as exc:
            self._call_ui(self._job_finished, job_id, "failed", None, str(exc))
        else:
            output = result.get("md_path") or result.get("html_path")
            self._call_ui(self._job_finished, job_id, "completed", output, None)
        finally:
            self._call_ui(self._clear_active_cancel)

    def _cancel_active_job(self) -> None:
        cancel_event = self._active_cancel_event
        if cancel_event is None:
            self._set_run_message("No active job to cancel.")
            return
        if not cancel_event.is_set():
            cancel_event.set()
            try:
                self.query_one("#active-status", Static).update(
                    f"{self._active_job_id or 'job'} — cancellation requested..."
                )
                self.query_one("#cancel-job", Button).disabled = True
            except Exception:
                pass

    # ---------- UI thread callbacks ----------

    def _job_started(self, job_id: str, cancel_event: threading.Event) -> None:
        row = self._jobs.setdefault(job_id, {
            "job_id": job_id, "job_type": "video", "kind": "Job", "source": "",
            "status": "queued", "progress": 0, "output": None, "error": None,
        })
        row["status"] = "running"
        row.setdefault("progress", 0)
        self._active_job_id = job_id
        self._active_cancel_event = cancel_event
        self._refresh_jobs_table()
        try:
            self.query_one("#active-progress", ProgressBar).update(total=100, progress=float(row.get("progress", 0)))
            self.query_one("#active-status", Static).update(f"{job_id} — running")
            self.query_one("#cancel-job", Button).disabled = False
        except Exception:
            pass
        self._update_queue_message()

    def _clear_active_cancel(self) -> None:
        self._active_job_id = None
        self._active_cancel_event = None
        try:
            self.query_one("#cancel-job", Button).disabled = True
            self.query_one("#active-status", Static).update("No active job")
            self.query_one("#active-progress", ProgressBar).update(total=100, progress=0)
        except Exception:
            pass
        self._update_queue_message()

    def _job_finished(self, job_id: str, status: str, output: str | None, error: str | None) -> None:
        row = self._jobs.get(job_id)
        if row is not None:
            row["status"] = status
            if output:
                row["output"] = str(output)
            if error:
                row["error"] = str(error)
            if status == "completed":
                row["progress"] = 100
        self._refresh_jobs_table()
        self._update_queue_message()
        if status == "completed":
            self._refresh_outputs_table()
        else:
            self._set_run_message(f"Job {job_id} {status}" + (f": {error}" if error else ""))

    @staticmethod
    def _progress_for_event(row: dict[str, Any], event: dict[str, Any]) -> int:
        name = str(event.get("event") or "")
        progress = int(row.get("progress") or 0)
        if name == "run_started":
            row["status"] = "running"
            progress = max(progress, 1)
        elif name in ("run_completed", "job_completed"):
            progress = 100
            row["status"] = "completed"
        elif name in ("run_cancelled", "job_cancelled"):
            row["status"] = "cancelled"
        elif name in ("run_failed", "job_failed"):
            row["status"] = "failed"
            if event.get("error"):
                row["error"] = str(event.get("error"))
        elif name == "prep_started":
            progress = max(progress, 8)
        elif name in ("prep_completed", "prep_reused"):
            progress = max(progress, 18)
        elif name == "single_shot_attempt":
            progress = max(progress, 30)
        elif name == "single_shot_completed":
            progress = max(progress, 75)
        elif name == "fallback_to_chunking":
            progress = max(progress, 25)
        elif name == "chunk_plan":
            row["_chunk_total"] = int(event.get("total_windows") or 0)
            row["_chunk_done"] = 0
            progress = max(progress, 5)
        elif name in ("chunk_reused", "chunk_completed"):
            total = int(row.get("_chunk_total") or 0)
            done = int(row.get("_chunk_done") or 0) + 1
            row["_chunk_done"] = done
            if total > 0:
                progress = max(progress, min(94, round(5 + 89 * done / total)))
        elif name == "image_prepare_started":
            progress = max(progress, 10)
        elif name == "image_extraction_attempt":
            progress = max(progress, 25)
        elif name in ("image_extraction_completed", "image_reused"):
            progress = max(progress, 70)
        elif name == "bundle_plan":
            row["_bundle_kept"] = int(event.get("kept") or 0)
            row["_bundle_done"] = 0
            progress = max(progress, 5)
        elif name == "bundle_pass1_item_done":
            kept = int(row.get("_bundle_kept") or 0)
            done = int(row.get("_bundle_done") or 0) + 1
            row["_bundle_done"] = done
            if kept > 0:
                progress = max(progress, min(82, round(5 + 77 * done / kept)))
        elif name in ("bundle_pass2_attempt", "bundle_reused"):
            progress = max(progress, 85)
        elif name == "bundle_pass2_completed":
            progress = max(progress, 92)
        elif name == "artifacts_written":
            progress = max(progress, 95)
        row["progress"] = min(100, progress)
        return int(row["progress"])

    def _format_event(self, job_id: str, event: dict[str, Any]) -> str:
        name = str(event.get("event") or "log")
        ts = str(event.get("ts") or "")
        parts: list[str] = []
        message = event.get("message")
        if message:
            parts.append(str(message))
        for key, value in event.items():
            if key in ("event", "ts", "message", "job_id"):
                continue
            if value is None or value == "":
                continue
            text_value = str(value)
            if len(text_value) > 140:
                text_value = text_value[:137] + "..."
            parts.append(f"{key}={text_value}")
        details = " ".join(parts)
        if len(details) > 360:
            details = details[:357] + "..."
        return (
            f"[dim]{escape_markup(ts)}[/dim] "
            f"[bold]{escape_markup(job_id)}[/bold] "
            f"[cyan]{escape_markup(name)}[/cyan] "
            f"{escape_markup(details)}"
        )

    def _on_job_event(self, job_id: str, event: dict[str, Any]) -> None:
        try:
            self.query_one("#event-log", RichLog).write(self._format_event(job_id, event))
        except Exception:
            pass
        row = self._jobs.get(job_id)
        if row is None:
            row = {
                "job_id": job_id, "job_type": "video", "kind": "Job", "source": "",
                "status": "running", "progress": 0, "output": None, "error": None,
            }
            self._jobs[job_id] = row
        progress = self._progress_for_event(row, event)
        output = event.get("md_path") or event.get("html_path") or event.get("output_html")
        if isinstance(output, str) and output:
            row["output"] = output
        if event.get("error"):
            row["error"] = str(event.get("error"))
        self._refresh_jobs_table()
        if job_id == self._active_job_id:
            try:
                self.query_one("#active-progress", ProgressBar).update(total=100, progress=float(progress))
                self.query_one("#active-status", Static).update(
                    f"{job_id} — {row.get('status', 'running')} ({progress}%)"
                )
            except Exception:
                pass

    # ---------- tables / outputs ----------

    def _load_persisted_jobs(self, work_root: Path) -> None:
        try:
            states = jobs.list_jobs(work_root)
        except Exception:
            return
        for state in states:
            if not isinstance(state, dict):
                continue
            job_id = str(state.get("job_id") or "")
            if not job_id or job_id in self._jobs:
                continue
            service_kind = str(state.get("kind") or "video_storyboard")
            job_type = SERVICE_KIND_TO_JOB_TYPE.get(service_kind, "video")
            status = str(state.get("status") or "unknown")
            source_file = str(state.get("source_file") or state.get("video_file") or "")
            source_display = Path(source_file).name if source_file else str(state.get("source_stem") or "")
            output = state.get("md_path") or state.get("output_html")
            self._jobs[job_id] = {
                "job_id": job_id,
                "job_type": job_type,
                "kind": JOB_KIND_LABELS.get(job_type, service_kind),
                "source": source_display,
                "status": status,
                "progress": 100 if status == "completed" else 0,
                "output": output,
                "error": state.get("error"),
                "_chunk_total": 0,
                "_chunk_done": 0,
                "_bundle_kept": 0,
                "_bundle_done": 0,
            }

    def _refresh_jobs_table(self, reload_persisted: bool = False) -> None:
        if reload_persisted:
            work_root = Path(self._value("work-dir") or "work")
            self._load_persisted_jobs(work_root)
        self._jobs_order = list(self._jobs.keys())
        try:
            table = self.query_one("#jobs-table", DataTable)
        except Exception:
            return
        previous_cursor = table.cursor_row
        table.clear(columns=False)
        for job_id in self._jobs_order:
            row = self._jobs[job_id]
            status = str(row.get("status") or "")
            output = row.get("output") or ""
            source = str(row.get("source") or "")
            table.add_row(
                job_id,
                str(row.get("kind") or ""),
                source,
                status,
                f"{int(row.get('progress') or 0)}%",
                str(output),
                key=job_id,
            )
        if self._jobs_order:
            try:
                target = min(max(previous_cursor, 0), len(self._jobs_order) - 1)
                table.move_cursor(row=target)
            except Exception:
                pass

    def _refresh_outputs_table(self) -> None:
        output_root = Path(self._value("output-dir") or "output").expanduser()
        files: list[Path] = []
        if output_root.is_dir():
            files = [
                p for p in output_root.rglob("*")
                if p.is_file() and p.suffix.lower() in (".md", ".html")
            ]
            files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        self._output_files = files[:500]
        try:
            label = self.query_one("#outputs-dir-label", Static)
            label.update(f"Output directory: {output_root.resolve() if output_root.exists() else output_root} ({len(files)} file(s))")
        except Exception:
            pass
        try:
            table = self.query_one("#outputs-table", DataTable)
        except Exception:
            return
        previous_cursor = table.cursor_row
        table.clear(columns=False)
        for path in self._output_files:
            try:
                stat = path.stat()
                size = f"{stat.st_size / 1024:.1f} KB"
                modified = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")
                name = path.relative_to(output_root).as_posix() if output_root in path.parents or path.parent == output_root else str(path)
            except OSError:
                size = ""
                modified = ""
                name = str(path)
            table.add_row(name, path.suffix.lower().lstrip("."), size, modified, key=str(path))
        if self._output_files:
            try:
                target = min(max(previous_cursor, 0), len(self._output_files) - 1)
                table.move_cursor(row=target)
            except Exception:
                pass

    def _selected_job_row(self) -> dict[str, Any] | None:
        try:
            table = self.query_one("#jobs-table", DataTable)
            index = table.cursor_row
        except Exception:
            return None
        if not self._jobs_order and self._jobs:
            self._jobs_order = list(self._jobs.keys())
        if index < 0 or index >= len(self._jobs_order):
            return None
        return self._jobs.get(self._jobs_order[index])

    def _open_selected_job_output(self) -> None:
        row = self._selected_job_row()
        if row is None:
            self._notify("Select a job row first.", "warning")
            return
        output = row.get("output")
        if not output:
            self._notify(f"Job {row.get('job_id')} has no output path yet.", "warning")
            return
        path = Path(str(output))
        if not path.exists():
            self._notify(f"Output file not found: {path}", "error")
            return
        if open_path(path):
            self._notify(f"Opened {path.name}", "information")
        else:
            self._notify(f"Could not open {path}", "error")

    def _open_selected_output(self) -> None:
        try:
            table = self.query_one("#outputs-table", DataTable)
            index = table.cursor_row
        except Exception:
            index = -1
        if index < 0 or index >= len(self._output_files):
            self._notify("Select an output row first.", "warning")
            return
        path = self._output_files[index]
        if open_path(path):
            self._notify(f"Opened {path.name}", "information")
        else:
            self._notify(f"Could not open {path}", "error")

    def _notify(self, message: str, severity: str = "information") -> None:
        try:
            self.notify(message, severity=severity)
        except Exception:
            pass

    # ---------- events ----------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "add-queue":
            self._enqueue_form_job()
        elif button_id == "clear-input":
            try:
                self.query_one("#input-path", Input).value = ""
                self._set_run_message("")
            except Exception:
                pass
        elif button_id == "cancel-job":
            self._cancel_active_job()
        elif button_id == "open-job-output":
            self._open_selected_job_output()
        elif button_id == "refresh-jobs":
            self._refresh_jobs_table(reload_persisted=True)
            self._notify("Jobs refreshed.", "information")
        elif button_id == "clear-events":
            try:
                self.query_one("#event-log", RichLog).clear()
            except Exception:
                pass
        elif button_id == "refresh-outputs":
            self._refresh_outputs_table()
            self._notify("Outputs refreshed.", "information")
        elif button_id == "open-output":
            self._open_selected_output()
        elif button_id == "apply-settings":
            self._refresh_jobs_table(reload_persisted=True)
            self._refresh_outputs_table()
            self._notify("Settings applied; tables refreshed.", "information")


def main() -> None:
    app = StoryboardTUI()
    app.run()


if __name__ == "__main__":
    main()
