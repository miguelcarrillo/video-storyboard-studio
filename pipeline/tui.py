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

from pipeline import context as context_core
from pipeline import inbox as inbox_core
from pipeline import service as jobs
from pipeline import skills as skills_core
from pipeline.config import (
    DEFAULT_DEVICE,
    DEFAULT_FILENAME_MODE,
    DEFAULT_MOC_MIN_NOTES,
    DEFAULT_OUTPUT_LANGUAGE,
    DEFAULT_WHISPER_MODEL,
    PipelineConfig,
)
from pipeline.errors import PipelineCancelled
from pipeline.wiki import WikiStore

JOB_TYPE_OPTIONS = [
    ("Video storyboard (.mp4)", "video"),
    ("Single image note (.png/.jpg/...)", "image"),
    ("Image bundle folder (images -> one guide)", "bundle"),
]
JOB_KIND_LABELS = {
    "video": "Video storyboard",
    "image": "Image note",
    "bundle": "Image bundle",
    "inbox": "Inbox processor",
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
    SUB_TITLE = "TUI — jobs, inbox & wiki"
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
    #inbox-summary { margin: 0 0 1 0; color: $text-muted; height: auto; }
    #inbox-message { margin: 0 0 1 0; height: auto; }
    #inbox-table { height: 1fr; }
    #wiki-summary { margin: 0 0 1 0; color: $text-muted; height: auto; }
    #wiki-filter-row { height: auto; margin: 0 0 1 0; }
    #wiki-domain { width: 32; margin-right: 1; }
    #wiki-table { height: 2fr; }
    #wiki-preview { height: 1fr; margin-top: 1; border: round $primary; }
    #context-summary, #skills-summary { margin: 0 0 1 0; color: $text-muted; height: auto; }
    #context-filter-row, #skills-filter-row { height: auto; margin: 0 0 1 0; }
    #context-domain { width: 28; margin-right: 1; }
    #context-doc { width: 18; margin-right: 1; }
    #context-preview { height: 1fr; border: round $primary; }
    #skills-table { height: 2fr; }
    #skills-preview { height: 1fr; margin-top: 1; border: round $primary; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._jobs_order: list[str] = []
        self._output_files: list[Path] = []
        self._inbox_items: list[dict[str, Any]] = []
        self._inbox_request: inbox_core.InboxRequest | None = None
        self._wiki_notes: list[dict[str, Any]] = []
        self._wiki_domain_filter = "__all__"
        self._context_domain_filter = "__all__"
        self._context_doc_mode = "context"
        self._skills_records: list[dict[str, Any]] = []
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
        defaults = PipelineConfig()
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
            with TabPane("Inbox", id="tab-inbox"):
                yield Static("Inbox: no hub configured", id="inbox-summary")
                yield DataTable(id="inbox-table", cursor_type="row", zebra_stripes=True)
                with Horizontal(classes="button-row"):
                    yield Button("Process Inbox", id="inbox-process", variant="primary")
                    yield Button("Scan Inbox", id="inbox-scan")
                    yield Button("Cancel Active Job", id="inbox-cancel", variant="error")
                    yield Button("Open Hub", id="inbox-open-hub")
                yield Static("", id="inbox-message")
            with TabPane("Wiki", id="tab-wiki"):
                with Horizontal(id="wiki-filter-row"):
                    yield Select([("All domains", "__all__")], value="__all__", allow_blank=False, id="wiki-domain")
                    yield Button("Refresh Wiki", id="wiki-refresh", variant="primary")
                    yield Button("Open Selected Note", id="wiki-open")
                yield Static("Wiki: no domains yet", id="wiki-summary")
                yield DataTable(id="wiki-table", cursor_type="row", zebra_stripes=True)
                yield RichLog(id="wiki-preview", wrap=True, highlight=False, max_lines=500)
            with TabPane("Context", id="tab-context"):
                with Horizontal(id="context-filter-row"):
                    yield Select([("No domains yet", "__all__")], value="__all__", allow_blank=False, id="context-domain")
                    yield Select([("CONTEXT.md", "context"), ("MEMORY.md", "memory")], value="context", allow_blank=False, id="context-doc")
                    yield Button("Sync Context", id="context-sync", variant="primary")
                    yield Button("Open Selected Doc", id="context-open")
                yield Static("Context: no domains yet", id="context-summary")
                yield RichLog(id="context-preview", wrap=True, highlight=False, max_lines=2000)
            with TabPane("Skills", id="tab-skills"):
                with Horizontal(id="skills-filter-row"):
                    yield Button("Refresh Skills", id="skills-refresh", variant="primary")
                    yield Button("Approve / Promote", id="skills-approve")
                    yield Button("Reject", id="skills-reject", variant="error")
                    yield Button("Open SKILL.md", id="skills-open")
                yield Static("Skills: none", id="skills-summary")
                yield DataTable(id="skills-table", cursor_type="row", zebra_stripes=True)
                yield RichLog(id="skills-preview", wrap=True, highlight=False, max_lines=1000)
            with TabPane("Settings", id="tab-settings"):
                with VerticalScroll(id="settings-scroll"):
                    yield Label("Paths & Prompts", classes="section-title")
                    yield from self._labelled("Work directory", Input(value=str(defaults.work_dir), id="work-dir"))
                    yield from self._labelled("Output directory", Input(value=str(defaults.output_dir), id="output-dir"))
                    yield from self._labelled("Excluded directory (video)", Input(value=str(defaults.excluded_dir), id="excluded-dir"))
                    yield from self._labelled("Video prompt file", Input(value=str(defaults.prompt_file), id="video-prompt"))
                    yield from self._labelled("Image prompt file (also bundle pass 1)", Input(value=str(defaults.image_prompt_file), id="image-prompt"))
                    yield from self._labelled("Bundle prompt file (pass 2)", Input(value=str(defaults.bundle_prompt_file), id="bundle-prompt"))

                    yield Label("OpenCode & Output", classes="section-title")
                    yield from self._labelled(
                        "Output language",
                        Select([("English", "en"), ("Spanish", "es")], value=defaults.output_language, allow_blank=False, id="output-language"),
                    )
                    yield from self._labelled("Model override (optional)", Input(placeholder="provider/model", id="model"))
                    yield from self._labelled("OpenCode server URL (optional)", Input(placeholder="http://127.0.0.1:4096", id="attach"))
                    yield from self._labelled("Max width (px)", Input(value=str(defaults.max_width), id="max-width"))
                    yield from self._labelled("pHash threshold (frames/images)", Input(value=str(defaults.hash_threshold), id="hash-threshold"))
                    yield from self._labelled("Max retries per request", Input(value=str(defaults.max_retries), id="max-retries"))
                    yield from self._labelled("Max concurrent workers", Input(value=str(defaults.max_workers), id="max-workers"))
                    yield from self._labelled("Force rechunk / reanalyze (ignore caches)", Switch(value=defaults.force_rechunk, id="force-rechunk"))
                    yield from self._labelled(
                        "Filename mode (image notes / bundles)",
                        Select([("Content title slug", "content"), ("Source stem", "source")], value=defaults.filename_mode, allow_blank=False, id="filename-mode"),
                    )
                    yield from self._labelled("Slug max length", Input(value=str(defaults.slug_max_length), id="slug-max-length"))

                    yield Label("Inbox / Wiki", classes="section-title")
                    yield from self._labelled("Knowledge hub root", Input(value=".", id="hub-root"))
                    yield from self._labelled("Inbox directory (relative to hub root)", Input(value="inbox", id="inbox-dir"))
                    yield from self._labelled("Processed archive directory", Input(value="processed", id="processed-dir"))
                    yield from self._labelled("Domains directory", Input(value="domains", id="domains-dir"))
                    yield from self._labelled("Shared context index directory", Input(value="shared", id="shared-dir"))
                    yield from self._labelled("State registry file", Input(value="state.json", id="state-file"))
                    yield from self._labelled("Default fallback domain", Input(value="unclassified", id="inbox-default-domain"))
                    yield from self._labelled("MOC threshold (notes per topic tag)", Input(value=str(DEFAULT_MOC_MIN_NOTES), id="inbox-moc-min-notes"))
                    yield from self._labelled("Archive processed inputs", Switch(value=True, id="inbox-archive"))
                    yield from self._labelled("Force re-process unchanged items", Switch(value=False, id="inbox-force"))
                    yield from self._labelled("CONTEXT.md line cap", Input(value="240", id="context-max-lines"))

                    yield Label("Video Settings", classes="section-title")
                    yield from self._labelled("Whisper model", Input(value=defaults.whisper_model, id="whisper-model"))
                    yield from self._labelled(
                        "Device",
                        Select([("CPU", "cpu"), ("CUDA", "cuda")], value=defaults.device, allow_blank=False, id="device"),
                    )
                    yield from self._labelled("Sample FPS", Input(value=str(defaults.sample_fps), id="sample-fps"))
                    yield from self._labelled(
                        "Chunk mode",
                        Select([("auto", "auto"), ("on", "on"), ("off", "off")], value=defaults.chunk_mode, allow_blank=False, id="chunk-mode"),
                    )
                    yield from self._labelled("Chunk threshold (seconds, auto)", Input(value=str(int(defaults.chunk_threshold_sec)), id="chunk-threshold-seconds"))
                    yield from self._labelled("Chunk length (seconds)", Input(value=str(int(defaults.chunk_sec)), id="chunk-seconds"))
                    yield from self._labelled("Chunk overlap (seconds)", Input(value=str(int(defaults.overlap_sec)), id="chunk-overlap-seconds"))
                    yield from self._labelled("Skip prep (reuse transcript/frames)", Switch(value=defaults.skip_prep, id="skip-prep"))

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
        self.query_one("#inbox-table", DataTable).add_columns(
            "Item", "Type", "Routing", "Status", "SHA-256"
        )
        self.query_one("#wiki-table", DataTable).add_columns(
            "Domain", "Kind", "Title", "Tags", "File"
        )
        self.query_one("#skills-table", DataTable).add_columns(
            "Domain", "State", "Slug", "Title", "Updated"
        )
        self.query_one("#active-progress", ProgressBar).update(total=100, progress=0)
        self._refresh_jobs_table(reload_persisted=True)
        self._refresh_outputs_table()
        self._refresh_inbox_table(rescan=True, create=False)
        self._refresh_wiki_tables(update_domain_options=True)
        self._refresh_context_tables(update_domain_options=True)
        self._refresh_skills_table()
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

    def _pipeline_config_from_form(self) -> PipelineConfig:
        raw_input = self._value("input-path")
        input_path = Path(raw_input).expanduser() if raw_input else Path(".")
        config = PipelineConfig(
            inputs_dir=input_path if input_path.is_dir() else input_path.parent,
            excluded_dir=Path(self._value("excluded-dir") or "excluded").expanduser(),
            work_dir=Path(self._value("work-dir") or "work").expanduser(),
            output_dir=Path(self._value("output-dir") or "output").expanduser(),
            prompt_file=Path(self._value("video-prompt") or "prompts/agent_final.md").expanduser(),
            image_prompt_file=Path(self._value("image-prompt") or "prompts/screenshot_final.md").expanduser(),
            bundle_prompt_file=Path(self._value("bundle-prompt") or "prompts/bundle_final.md").expanduser(),
            filename_mode=self._select_value("filename-mode"),
            slug_max_length=self._int_field("slug-max-length", "Slug max length", 1),
            whisper_model=self._value("whisper-model") or DEFAULT_WHISPER_MODEL,
            device=self._select_value("device") or DEFAULT_DEVICE,
            sample_fps=self._float_field("sample-fps", "Sample FPS", 0.01),
            hash_threshold=self._int_field("hash-threshold", "pHash threshold", 0),
            max_width=self._int_field("max-width", "Max width", 1),
            chunk_mode=self._select_value("chunk-mode"),
            chunk_threshold_sec=self._float_field("chunk-threshold-seconds", "Chunk threshold", 1.0),
            chunk_sec=self._float_field("chunk-seconds", "Chunk length", 1.0),
            overlap_sec=self._float_field("chunk-overlap-seconds", "Chunk overlap", 0.0),
            output_language=self._select_value("output-language") or DEFAULT_OUTPUT_LANGUAGE,
            model=self._value("model") or None,
            attach=self._value("attach") or None,
            skip_prep=self._switch("skip-prep"),
            force_rechunk=self._switch("force-rechunk"),
            max_retries=self._int_field("max-retries", "Max retries", 0),
            max_workers=self._int_field("max-workers", "Max workers", 1),
        )
        config.validate()
        return config

    def _build_request_from_form(self) -> tuple[str, Any, str, str]:
        job_type = self._select_value("job-type")
        raw_input = self._value("input-path")
        if not raw_input:
            raise ValueError("Input path is required.")
        input_path = Path(raw_input).expanduser()
        config = self._pipeline_config_from_form()

        if job_type == "video":
            if not input_path.is_file():
                raise ValueError(f"Video file not found: {input_path}")
            base_instructions = self._read_prompt(str(config.prompt_file), "Video prompt file")
            excluded_files = (
                sorted(p.name for p in config.excluded_dir.iterdir() if p.is_file())
                if config.excluded_dir.is_dir() else []
            )
            request = jobs.VideoJobRequest.from_config(
                config,
                video_path=input_path,
                excluded_files=excluded_files,
                base_instructions=base_instructions,
            )
            return "video", request, str(input_path), input_path.stem

        if job_type == "image":
            if not input_path.is_file():
                raise ValueError(f"Image file not found: {input_path}")
            base_instructions = self._read_prompt(str(config.image_prompt_file), "Image prompt file")
            request = jobs.ImageJobRequest.from_config(
                config,
                image_path=input_path,
                base_instructions=base_instructions,
            )
            return "image", request, str(input_path), input_path.stem

        if job_type == "bundle":
            if not input_path.is_dir():
                raise ValueError(f"Bundle folder not found: {input_path}")
            image_instructions = self._read_prompt(str(config.image_prompt_file), "Image prompt file")
            bundle_instructions = self._read_prompt(str(config.bundle_prompt_file), "Bundle prompt file")
            request = jobs.BundleJobRequest.from_config(
                config,
                bundle_dir=input_path,
                bundle_name=None,
                image_instructions=image_instructions,
                bundle_instructions=bundle_instructions,
            )
            return "bundle", request, str(input_path), input_path.name

        raise ValueError(f"Unknown job type: {job_type!r}")

    def _build_inbox_request(self) -> inbox_core.InboxRequest:
        config = self._pipeline_config_from_form()
        hub_root = Path(self._value("hub-root") or ".").expanduser()
        return inbox_core.InboxRequest(
            root=hub_root,
            inbox_dir=Path(self._value("inbox-dir") or "inbox").expanduser(),
            processed_dir=Path(self._value("processed-dir") or "processed").expanduser(),
            domains_dir=Path(self._value("domains-dir") or "domains").expanduser(),
            shared_dir=Path(self._value("shared-dir") or "shared").expanduser(),
            work_dir=Path(self._value("work-dir") or "work").expanduser(),
            state_file=Path(self._value("state-file") or "state.json").expanduser(),
            video_prompt_file=Path(self._value("video-prompt") or "prompts/agent_final.md").expanduser(),
            image_prompt_file=Path(self._value("image-prompt") or "prompts/screenshot_final.md").expanduser(),
            bundle_prompt_file=Path(self._value("bundle-prompt") or "prompts/bundle_final.md").expanduser(),
            excluded_dir=Path(self._value("excluded-dir") or "excluded").expanduser(),
            output_language=config.output_language,
            model=config.model,
            attach=config.attach,
            whisper_model=config.whisper_model,
            device=config.device,
            sample_fps=config.sample_fps,
            hash_threshold=config.hash_threshold,
            max_width=config.max_width,
            skip_prep=config.skip_prep,
            chunk_mode=config.chunk_mode,
            chunk_threshold_sec=config.chunk_threshold_sec,
            chunk_sec=config.chunk_sec,
            overlap_sec=config.overlap_sec,
            max_retries=config.max_retries,
            force_rechunk=config.force_rechunk,
            max_workers=config.max_workers,
            filename_mode=config.filename_mode,
            slug_max_length=config.slug_max_length,
            archive=self._switch("inbox-archive"),
            force=self._switch("inbox-force"),
            dry_run=False,
            moc_min_notes=self._int_field("inbox-moc-min-notes", "MOC threshold", 1),
            default_domain=self._value("inbox-default-domain") or "unclassified",
            quiet=True,
        )

    def _enqueue_inbox_job(self) -> None:
        try:
            request = self._build_inbox_request()
        except Exception as exc:
            self._set_inbox_message(f"Error: {exc}")
            return
        job_id = jobs.new_job_id("inbox")
        self._jobs[job_id] = {
            "job_id": job_id,
            "job_type": "inbox",
            "kind": JOB_KIND_LABELS["inbox"],
            "source": str(request.inbox_path),
            "status": "queued",
            "progress": 0,
            "output": None,
            "error": None,
            "_inbox_total": 0,
            "_inbox_done": 0,
        }
        self._refresh_jobs_table()
        with self._queue_lock:
            self._queue.append((job_id, "inbox", request))
            start_worker = not self._worker_alive
            if start_worker:
                self._worker_alive = True
        self._update_queue_message()
        self._set_inbox_message(f"Queued {job_id} (Inbox processor): {request.inbox_path}")
        self._set_run_message(f"Queued {job_id} (Inbox processor): {request.inbox_path}")
        if start_worker:
            thread = threading.Thread(target=self._queue_worker, name="storyboard-tui-worker", daemon=True)
            self._worker_thread = thread
            thread.start()

    # ---------- job queue worker ----------

    def _set_run_message(self, text: str) -> None:
        try:
            self.query_one("#run-message", Static).update(text)
        except Exception:
            pass

    def _set_inbox_message(self, text: str) -> None:
        try:
            self.query_one("#inbox-message", Static).update(text)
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
            elif job_type == "bundle":
                result = jobs.run_bundle_job(
                    request, job_id=job_id, emit=on_event, cancel_event=cancel_event,
                    events_jsonl=False, quiet=True,
                )
            else:
                result = inbox_core.process_inbox(
                    request, emit=on_event, cancel_event=cancel_event,
                )
        except PipelineCancelled as exc:
            self._call_ui(self._job_finished, job_id, "cancelled", None, str(exc) or "Cancelled")
        except Exception as exc:
            self._call_ui(self._job_finished, job_id, "failed", None, str(exc))
        else:
            output = result.get("md_path") or result.get("html_path") or result.get("output_path")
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
        if row is not None and row.get("job_type") == "inbox":
            if status == "completed":
                self._set_inbox_message(f"Inbox pass completed. Wiki: {row.get('output') or ''}")
                self._refresh_inbox_table(rescan=True, create=False)
                self._refresh_wiki_tables(update_domain_options=True)
                self._refresh_context_tables(update_domain_options=True)
                self._refresh_skills_table()
            else:
                self._set_inbox_message(f"Inbox pass {status}" + (f": {error}" if error else ""))
        if status == "completed":
            self._refresh_outputs_table()
        else:
            self._set_run_message(f"Job {job_id} {status}" + (f": {error}" if error else ""))

    @staticmethod
    def _progress_for_inbox_event(row: dict[str, Any], event: dict[str, Any]) -> int:
        name = str(event.get("event") or "")
        progress = int(row.get("progress") or 0)
        if name == "inbox_scan_completed":
            row["_inbox_total"] = int(event.get("count") or 0)
            row["_inbox_done"] = 0
            progress = max(progress, 3)
        elif name in ("inbox_item_completed", "inbox_item_failed", "inbox_item_skipped", "inbox_item_planned"):
            total = int(row.get("_inbox_total") or 0)
            done = int(row.get("_inbox_done") or 0) + 1
            row["_inbox_done"] = done
            if total > 0:
                progress = max(progress, min(95, round(3 + 92 * done / total)))
            else:
                progress = max(progress, min(95, 3 + done * 5))
        elif name == "wiki_synced":
            progress = max(progress, 96)
        elif name == "inbox_run_completed":
            progress = 100
            row["status"] = "completed"
        row["progress"] = min(100, progress)
        return int(row["progress"])

    @staticmethod
    def _progress_for_event(row: dict[str, Any], event: dict[str, Any]) -> int:
        if row.get("job_type") == "inbox":
            return StoryboardTUI._progress_for_inbox_event(row, event)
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
        if row.get("job_type") != "inbox":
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

    # ---------- inbox / wiki tables ----------

    def _refresh_inbox_table(self, rescan: bool = True, create: bool = False) -> None:
        try:
            request = self._build_inbox_request()
        except Exception as exc:
            self._set_inbox_message(f"Error: {exc}")
            return
        self._inbox_request = request
        rows: list[dict[str, Any]] = []
        try:
            if create:
                inbox_core.ensure_hub_layout(request, create_index=True)
            if rescan:
                state = inbox_core.load_state(request.state_path)
                index = inbox_core.load_context_index(request.shared_path)
                discovered = inbox_core.discover_inbox_items(request.inbox_path)
                for item in discovered:
                    digest = inbox_core.item_sha256(item["path"])
                    prior = state["items"].get(item["key"])
                    if isinstance(prior, dict) and prior.get("sha256") == digest and prior.get("status") == "completed":
                        status = "unchanged"
                    elif isinstance(prior, dict) and prior.get("status") == "completed":
                        status = "modified"
                    else:
                        status = "new"
                    explicit = item.get("explicit_domain")
                    if explicit:
                        routing = f"{explicit} (explicit)"
                    else:
                        guessed = inbox_core.classify_domain(
                            item["key"],
                            index,
                            default=request.default_domain,
                        )
                        routing = f"auto ({guessed})"
                    rows.append({
                        **item,
                        "sha256": digest,
                        "status": status,
                        "routing": routing,
                    })
                self._inbox_items = rows
            else:
                rows = list(self._inbox_items)
            counts = {status: sum(1 for row in rows if row.get("status") == status) for status in ("new", "modified", "unchanged")}
            if not request.inbox_path.is_dir():
                summary = f"Inbox: {request.inbox_path} (not found yet)"
            else:
                summary = (
                    f"Inbox: {request.inbox_path} — {len(rows)} item(s): "
                    f"{counts['new']} new, {counts['modified']} modified, {counts['unchanged']} unchanged"
                )
            self.query_one("#inbox-summary", Static).update(summary)
        except Exception as exc:
            rows = []
            self._inbox_items = []
            self._set_inbox_message(f"Scan error: {exc}")
        try:
            table = self.query_one("#inbox-table", DataTable)
            table.clear(columns=False)
            for row in rows:
                table.add_row(
                    str(row.get("key") or ""),
                    str(row.get("kind") or ""),
                    str(row.get("routing") or ""),
                    str(row.get("status") or ""),
                    str(row.get("sha256") or "")[:12],
                    key=str(row.get("key") or ""),
                )
        except Exception:
            pass

    def _refresh_wiki_tables(self, update_domain_options: bool = True) -> None:
        try:
            request = self._build_inbox_request()
            try:
                moc_min = int(self._value("inbox-moc-min-notes") or "5")
            except ValueError:
                moc_min = 5
            store = WikiStore(request.domains_path, moc_min_notes=max(1, moc_min))
            domains = store.list_domains()
            select = self.query_one("#wiki-domain", Select)
            if self._wiki_domain_filter not in domains:
                self._wiki_domain_filter = "__all__"
            if update_domain_options:
                options = [("All domains", "__all__")] + [(domain, domain) for domain in domains]
                select.set_options(options)
                select.value = self._wiki_domain_filter
            filter_domain = None if self._wiki_domain_filter == "__all__" else self._wiki_domain_filter
            notes = store.list_all_notes(filter_domain)
            self._wiki_notes = notes
            table = self.query_one("#wiki-table", DataTable)
            table.clear(columns=False)
            for note in notes:
                path = Path(note["path"])
                try:
                    rel = path.resolve().relative_to(request.domains_path.resolve()).as_posix()
                except (ValueError, OSError):
                    rel = str(path)
                table.add_row(
                    str(note.get("domain") or ""),
                    str(note.get("kind") or ""),
                    str(note.get("title") or ""),
                    ", ".join(str(tag) for tag in (note.get("tags") or [])),
                    rel,
                    key=str(path),
                )
            domain_text = ", ".join(domains) if domains else "none"
            summary = (
                f"Wiki: {len(notes)} note(s) in {len(domains)} domain(s) "
                f"({domain_text}) under {request.domains_path}"
            )
            self.query_one("#wiki-summary", Static).update(summary)
            self._update_wiki_preview()
        except Exception as exc:
            self._wiki_notes = []
            try:
                self.query_one("#wiki-summary", Static).update(f"Wiki error: {exc}")
            except Exception:
                pass

    def _selected_wiki_note(self) -> dict[str, Any] | None:
        try:
            index = self.query_one("#wiki-table", DataTable).cursor_row
        except Exception:
            return None
        if index < 0 or index >= len(self._wiki_notes):
            return None
        return self._wiki_notes[index]

    def _update_wiki_preview(self) -> None:
        try:
            preview = self.query_one("#wiki-preview", RichLog)
            preview.clear()
            note = self._selected_wiki_note()
            if note is None:
                return
            path = Path(note["path"])
            if path.is_file():
                preview.write(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            pass

    def _open_selected_wiki_note(self) -> None:
        note = self._selected_wiki_note()
        if note is None:
            self._notify("Select a wiki note first.", "warning")
            return
        path = Path(note["path"])
        if open_path(path):
            self._notify(f"Opened {path.name}", "information")
        else:
            self._notify(f"Could not open {path}", "error")

    def _open_inbox_hub(self) -> None:
        try:
            request = self._build_inbox_request()
        except Exception as exc:
            self._set_inbox_message(f"Error: {exc}")
            return
        target = Path(request.root)
        if not target.exists():
            self._set_inbox_message(f"Hub root not found: {target}")
            return
        if open_path(target):
            self._set_inbox_message(f"Opened hub root: {target}")
        else:
            self._set_inbox_message(f"Could not open hub root: {target}")

    # ---------- context / memory / skills tables ----------

    @staticmethod
    def _discover_context_domains(domains_path: Path) -> list[str]:
        root = Path(domains_path)
        if not root.is_dir():
            return []
        return sorted(
            child.name for child in root.iterdir()
            if child.is_dir() and not child.name.startswith(".")
        )

    def _refresh_context_tables(self, update_domain_options: bool = True) -> None:
        try:
            request = self._build_inbox_request()
        except Exception as exc:
            try:
                self.query_one("#context-summary", Static).update(f"Context error: {exc}")
            except Exception:
                pass
            return
        domains = self._discover_context_domains(request.domains_path)
        if self._context_domain_filter not in domains:
            self._context_domain_filter = domains[0] if domains else "__all__"
        try:
            domain_select = self.query_one("#context-domain", Select)
            if update_domain_options:
                options = [(domain, domain) for domain in domains] or [("No domains yet", "__all__")]
                domain_select.set_options(options)
                domain_select.value = self._context_domain_filter
            doc_select = self.query_one("#context-doc", Select)
            self._context_doc_mode = str(doc_select.value or "context")
        except Exception:
            pass
        self._refresh_context_preview(request)

    def _refresh_context_preview(self, request: inbox_core.InboxRequest | None = None) -> None:
        try:
            if request is None:
                request = self._build_inbox_request()
        except Exception as exc:
            try:
                self.query_one("#context-summary", Static).update(f"Context error: {exc}")
            except Exception:
                pass
            return
        domain = self._context_domain_filter
        try:
            preview = self.query_one("#context-preview", RichLog)
            preview.clear()
            if not domain or domain == "__all__":
                self.query_one("#context-summary", Static).update(
                    f"Context: no domains yet under {request.domains_path}"
                )
                return
            ctx_path = context_core.context_path(request.domains_path, domain)
            mem_path = context_core.memory_md_path(request.domains_path, domain)
            path = mem_path if self._context_doc_mode == "memory" else ctx_path
            ctx_lines = 0
            if ctx_path.is_file():
                ctx_lines = len(ctx_path.read_text(encoding="utf-8", errors="replace").splitlines())
            memory = context_core.load_memory(request.domains_path, domain)
            records = skills_core.list_skills(request.domains_path, domain)
            active = sum(1 for record in records if record.get("status") == "active")
            staged = sum(1 for record in records if record.get("status") == "staged")
            exists_note = "" if path.is_file() else " (missing — click Sync Context)"
            summary = (
                f"Context: {domain} · {path.name}{exists_note} · CONTEXT {ctx_lines} line(s) · "
                f"baseline {len(memory.get('baseline') or [])}, experiments {len(memory.get('experiments') or [])}, "
                f"ruled_out {len(memory.get('ruled_out') or [])} · skills active {active}, staged {staged}"
            )
            self.query_one("#context-summary", Static).update(summary)
            if path.is_file():
                preview.write(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            pass

    def _sync_context_current(self) -> None:
        try:
            request = self._build_inbox_request()
            max_lines = self._int_field("context-max-lines", "CONTEXT.md line cap", 20)
        except Exception as exc:
            self._notify(f"Sync failed: {exc}", "error")
            return
        domains = self._discover_context_domains(request.domains_path)
        domain = self._context_domain_filter
        if not domain or domain == "__all__":
            if not domains:
                self._notify("No domains yet. Process inbox items first or create a domain wiki note.", "warning")
                return
            domain = domains[0]
        try:
            summary = context_core.sync_domain_context(
                request.domains_path,
                domain,
                max_context_lines=max_lines,
            )
            self._context_domain_filter = domain
            self._refresh_context_tables(update_domain_options=True)
            self._refresh_skills_table()
            self._refresh_wiki_tables(update_domain_options=True)
            self._notify(
                f"Synced {domain}: context {summary['context_action']} ({summary['context_lines']} lines), "
                f"memory {summary['memory_action']}, staged skills {summary['staged_skills']}.",
                "information",
            )
        except Exception as exc:
            self._notify(f"Sync failed: {exc}", "error")

    def _open_selected_context_doc(self) -> None:
        try:
            request = self._build_inbox_request()
        except Exception as exc:
            self._notify(f"Could not open context doc: {exc}", "error")
            return
        domain = self._context_domain_filter
        if not domain or domain == "__all__":
            self._notify("Select a domain first.", "warning")
            return
        path = (
            context_core.memory_md_path(request.domains_path, domain)
            if self._context_doc_mode == "memory"
            else context_core.context_path(request.domains_path, domain)
        )
        if not path.is_file():
            self._notify(f"File not found: {path}. Click Sync Context first.", "warning")
            return
        if open_path(path):
            self._notify(f"Opened {path.name}", "information")
        else:
            self._notify(f"Could not open {path}", "error")

    def _refresh_skills_table(self) -> None:
        try:
            request = self._build_inbox_request()
        except Exception as exc:
            try:
                self.query_one("#skills-summary", Static).update(f"Skills error: {exc}")
            except Exception:
                pass
            return
        try:
            records = skills_core.list_skills(request.domains_path)
            self._skills_records = records
            table = self.query_one("#skills-table", DataTable)
            table.clear(columns=False)
            for record in records:
                table.add_row(
                    str(record.get("domain") or ""),
                    str(record.get("status") or ""),
                    str(record.get("slug") or ""),
                    str(record.get("title") or ""),
                    str(record.get("updated_at") or ""),
                    key=str(record.get("path") or ""),
                )
            staged = sum(1 for record in records if record.get("status") == "staged")
            active = sum(1 for record in records if record.get("status") == "active")
            rejected = sum(1 for record in records if record.get("status") == "rejected")
            self.query_one("#skills-summary", Static).update(
                f"Skills: {len(records)} total ({staged} staged, {active} active, {rejected} rejected) "
                f"under {request.domains_path}"
            )
            self._update_skills_preview()
        except Exception as exc:
            self._skills_records = []
            try:
                self.query_one("#skills-summary", Static).update(f"Skills error: {exc}")
            except Exception:
                pass

    def _selected_skill(self) -> dict[str, Any] | None:
        try:
            index = self.query_one("#skills-table", DataTable).cursor_row
        except Exception:
            return None
        if index < 0 or index >= len(self._skills_records):
            return None
        return self._skills_records[index]

    def _update_skills_preview(self) -> None:
        try:
            preview = self.query_one("#skills-preview", RichLog)
            preview.clear()
            record = self._selected_skill()
            if record is None:
                return
            path = Path(record["path"])
            if path.is_file():
                preview.write(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            pass

    def _approve_selected_skill(self) -> None:
        record = self._selected_skill()
        if record is None:
            self._notify("Select a staged skill first.", "warning")
            return
        if record.get("status") != "staged":
            self._notify(f"Only staged skills can be approved (selected: {record.get('status')}).", "warning")
            return
        try:
            request = self._build_inbox_request()
            max_lines = self._int_field("context-max-lines", "CONTEXT.md line cap", 20)
            promoted = skills_core.promote_skill(request.domains_path, record["domain"], record["slug"])
            context_core.sync_domain_context(request.domains_path, promoted["domain"], max_context_lines=max_lines)
            self._refresh_skills_table()
            self._refresh_context_tables(update_domain_options=False)
            self._notify(f"Approved skill {promoted['domain']}/{promoted['slug']} -> active.", "information")
        except Exception as exc:
            self._notify(f"Approval failed: {exc}", "error")

    def _reject_selected_skill(self) -> None:
        record = self._selected_skill()
        if record is None:
            self._notify("Select a staged skill first.", "warning")
            return
        if record.get("status") != "staged":
            self._notify(f"Only staged skills can be rejected (selected: {record.get('status')}).", "warning")
            return
        try:
            request = self._build_inbox_request()
            max_lines = self._int_field("context-max-lines", "CONTEXT.md line cap", 20)
            rejected = skills_core.reject_skill(
                request.domains_path, record["domain"], record["slug"], reason="Rejected in TUI review",
            )
            context_core.sync_domain_context(request.domains_path, rejected["domain"], max_context_lines=max_lines)
            self._refresh_skills_table()
            self._refresh_context_tables(update_domain_options=False)
            self._notify(f"Rejected skill {rejected['domain']}/{rejected['slug']}.", "information")
        except Exception as exc:
            self._notify(f"Rejection failed: {exc}", "error")

    def _open_selected_skill(self) -> None:
        record = self._selected_skill()
        if record is None:
            self._notify("Select a skill first.", "warning")
            return
        path = Path(record["path"])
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
            self._refresh_inbox_table(rescan=True, create=False)
            self._refresh_wiki_tables(update_domain_options=True)
            self._refresh_context_tables(update_domain_options=True)
            self._refresh_skills_table()
            self._notify("Settings applied; tables refreshed.", "information")
        elif button_id == "inbox-scan":
            self._refresh_inbox_table(rescan=True, create=True)
            self._set_inbox_message("Inbox scanned.")
        elif button_id == "inbox-process":
            self._enqueue_inbox_job()
        elif button_id == "inbox-cancel":
            self._cancel_active_job()
        elif button_id == "inbox-open-hub":
            self._open_inbox_hub()
        elif button_id == "wiki-refresh":
            self._refresh_wiki_tables(update_domain_options=True)
            self._notify("Wiki refreshed.", "information")
        elif button_id == "wiki-open":
            self._open_selected_wiki_note()
        elif button_id == "context-sync":
            self._sync_context_current()
        elif button_id == "context-open":
            self._open_selected_context_doc()
        elif button_id == "skills-refresh":
            self._refresh_skills_table()
            self._notify("Skills refreshed.", "information")
        elif button_id == "skills-approve":
            self._approve_selected_skill()
        elif button_id == "skills-reject":
            self._reject_selected_skill()
        elif button_id == "skills-open":
            self._open_selected_skill()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "wiki-domain":
            self._wiki_domain_filter = str(event.value) or "__all__"
            self._refresh_wiki_tables(update_domain_options=False)
        elif event.select.id == "context-domain":
            self._context_domain_filter = str(event.value) or "__all__"
            self._refresh_context_preview()
        elif event.select.id == "context-doc":
            self._context_doc_mode = str(event.value) or "context"
            self._refresh_context_preview()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        try:
            if event.data_table.id == "wiki-table":
                self._update_wiki_preview()
            elif event.data_table.id == "skills-table":
                self._update_skills_preview()
        except Exception:
            pass


def main() -> None:
    app = StoryboardTUI()
    app.run()


if __name__ == "__main__":
    main()
