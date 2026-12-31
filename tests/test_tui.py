import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from textual.widgets import Button, DataTable, Input, RichLog, Select, Static, Switch, TabbedContent

from pipeline import context as context_core
from pipeline import inbox as inbox_core
from pipeline import service as jobs
from pipeline import tui
from pipeline.errors import PipelineCancelled
from pipeline.service import BundleJobRequest, ImageJobRequest, VideoJobRequest
from pipeline.tui import StoryboardTUI
from pipeline.wiki import WikiStore


async def wait_for(predicate, pilot, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await pilot.pause(0.05)
    raise AssertionError("Timed out waiting for TUI state.")


def make_fake_image_service(output_dir: Path, events_sent: list | None = None):
    def fake_run_image_job(request, *, job_id=None, emit=None, cancel_event=None, events_jsonl=False, quiet=False, **kwargs):
        if events_sent is not None:
            events_sent.append({"quiet": quiet, "job_id": job_id, "request": request})
        out = Path(request.output_root) / "example-note.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("# Example Note\n", encoding="utf-8")
        events = [
            {"event": "run_started", "ts": "2026-01-01T00:00:00", "kind": "image_note", "source": str(request.image_path)},
            {"event": "image_prepare_started", "ts": "2026-01-01T00:00:01", "source": str(request.image_path)},
            {"event": "image_extraction_attempt", "ts": "2026-01-01T00:00:02", "attempt": 1},
            {"event": "image_extraction_completed", "ts": "2026-01-01T00:00:03", "items": 1},
            {"event": "artifacts_written", "ts": "2026-01-01T00:00:04", "md_path": str(out)},
            {"event": "run_completed", "ts": "2026-01-01T00:00:05", "md_path": str(out), "items": 1},
            {"event": "job_completed", "ts": "2026-01-01T00:00:05", "job_id": job_id, "status": "completed", "md_path": str(out), "items": 1},
        ]
        if emit is not None:
            for event in events:
                emit(event)
        return {"job_id": job_id, "kind": "image_note", "md_path": str(out), "items": 1}
    return fake_run_image_job


class TuiCliTests(unittest.TestCase):
    def test_module_help_and_unknown_command(self):
        r = subprocess.run([sys.executable, "-m", "pipeline", "--help"], capture_output=True, text=True, cwd=Path.cwd())
        self.assertEqual(r.returncode, 0)
        self.assertIn("python -m pipeline tui", r.stdout)
        r2 = subprocess.run([sys.executable, "-m", "pipeline", "tui", "--help"], capture_output=True, text=True, cwd=Path.cwd())
        self.assertEqual(r2.returncode, 0)
        self.assertIn("python -m pipeline tui", r2.stdout)
        r3 = subprocess.run([sys.executable, "-m", "pipeline", "nope"], capture_output=True, text=True, cwd=Path.cwd())
        self.assertNotEqual(r3.returncode, 0)
        self.assertIn("Unknown command", r3.stderr)


class StoryboardTuiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_tui_"))
        self.work = self.tmp / "work"
        self.output = self.tmp / "output"
        self.inputs = self.tmp / "inputs"
        self.inputs.mkdir()
        (self.inputs / "one.png").write_bytes(b"fake image one")
        (self.inputs / "two.png").write_bytes(b"fake image two")
        self.video = self.tmp / "video.mp4"
        self.video.write_bytes(b"fake video")
        self.bundle = self.tmp / "bundle-topic"
        self.bundle.mkdir()
        (self.bundle / "shot.png").write_bytes(b"fake bundle image")
        self.excluded = self.tmp / "excluded"
        self.excluded.mkdir()
        (self.excluded / "ignore.txt").write_text("ignored", encoding="utf-8")
        self.repo_root = Path.cwd()
        self.video_prompt = str(self.repo_root / "prompts" / "agent_final.md")
        self.image_prompt = str(self.repo_root / "prompts" / "screenshot_final.md")
        self.bundle_prompt = str(self.repo_root / "prompts" / "bundle_final.md")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _set_paths(self, app):
        app.query_one("#work-dir", Input).value = str(self.work)
        app.query_one("#output-dir", Input).value = str(self.output)
        app.query_one("#excluded-dir", Input).value = str(self.excluded)
        app.query_one("#video-prompt", Input).value = self.video_prompt
        app.query_one("#image-prompt", Input).value = self.image_prompt
        app.query_one("#bundle-prompt", Input).value = self.bundle_prompt
        app.query_one("#kb-root", Input).value = str(self.tmp / "kb")
        app.query_one("#kb-reindex", Switch).value = True
        # Isolate tests from any persisted jobs in the developer's local work/_jobs directory.
        app._jobs.clear()
        app._jobs_order.clear()
        app._refresh_jobs_table()

    def _set_inbox_paths(self, app, hub_root: Path):
        self._set_paths(app)
        app.query_one("#hub-root", Input).value = str(hub_root)
        app.query_one("#inbox-dir", Input).value = "inbox"
        app.query_one("#processed-dir", Input).value = "processed"
        app.query_one("#domains-dir", Input).value = "domains"
        app.query_one("#shared-dir", Input).value = "shared"
        app.query_one("#state-file", Input).value = "state.json"
        app.query_one("#work-dir", Input).value = str(hub_root / "work")
        app.query_one("#inbox-default-domain", Input).value = "unclassified"
        app.query_one("#inbox-moc-min-notes", Input).value = "5"
        app.query_one("#context-max-lines", Input).value = "240"
        app.query_one("#inbox-archive", Switch).value = True
        app.query_one("#inbox-force", Switch).value = False

    async def test_mount_image_job_queue_events_outputs(self):
        app = StoryboardTUI()
        captured: list = []
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            self._set_paths(app)
            app.query_one("#job-type", Select).value = "image"
            app.query_one("#input-path", Input).value = str(self.inputs / "one.png")
            with mock.patch.object(jobs, "run_image_job", make_fake_image_service(self.output, captured)):
                await pilot.click("#add-queue")
                await wait_for(
                    lambda: len(app._jobs) == 1 and next(iter(app._jobs.values()))["status"] == "completed",
                    pilot,
                )
                await pilot.pause(0.1)

                # The TUI calls the service layer quietly (no terminal spam from worker threads).
                self.assertEqual(len(captured), 1)
                self.assertTrue(captured[0]["quiet"])
                request = captured[0]["request"]
                self.assertIsInstance(request, ImageJobRequest)
                self.assertEqual(request.image_path, self.inputs / "one.png")
                self.assertEqual(request.work_root, self.work)
                self.assertEqual(request.output_root, self.output)
                self.assertEqual(request.base_instructions, Path(self.image_prompt).read_text(encoding="utf-8"))

                job_id, row = next(iter(app._jobs.items()))
                self.assertEqual(row["status"], "completed")
                self.assertEqual(row["progress"], 100)
                self.assertEqual(row["job_type"], "image")
                self.assertTrue(row["output"].endswith("example-note.md"))

                # Job table, events log, outputs table updated.
                jobs_table = app.query_one("#jobs-table", DataTable)
                self.assertEqual(jobs_table.row_count, 1)
                outputs_table = app.query_one("#outputs-table", DataTable)
                self.assertEqual(outputs_table.row_count, 1)
                tabs = app.query_one("#tabs", TabbedContent)
                await pilot.click(tabs.get_tab("tab-events"))
                await wait_for(lambda: tabs.active == "tab-events", pilot)
                await pilot.pause(0.1)
                log = app.query_one("#event-log", RichLog)
                self.assertGreaterEqual(len(log.lines), 7)
                queue_text = str(app.query_one("#run-queue-status", Static).render())
                self.assertIn("idle", queue_text)
                self.assertIn("Queued", str(app.query_one("#run-message", Static).render()))

    async def test_queue_cancel_active_and_continue(self):
        app = StoryboardTUI()
        first_started = threading.Event()
        calls: list[str] = []

        def fake_run_image_job(request, *, job_id=None, emit=None, cancel_event=None, events_jsonl=False, quiet=False, **kwargs):
            calls.append(request.image_path.name)
            if emit is not None:
                emit({"event": "run_started", "ts": "2026-01-01T00:00:00", "kind": "image_note"})
            if request.image_path.name == "one.png":
                first_started.set()
                while not cancel_event.is_set():
                    time.sleep(0.02)
                raise PipelineCancelled("cancelled in test")
            out = Path(request.output_root) / "two-note.md"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("# Two\n", encoding="utf-8")
            if emit is not None:
                emit({"event": "run_completed", "ts": "2026-01-01T00:00:01", "md_path": str(out), "items": 1})
                emit({"event": "job_completed", "ts": "2026-01-01T00:00:02", "job_id": job_id, "status": "completed", "md_path": str(out)})
            return {"job_id": job_id, "kind": "image_note", "md_path": str(out), "items": 1}

        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            self._set_paths(app)
            app.query_one("#job-type", Select).value = "image"

            with mock.patch.object(jobs, "run_image_job", fake_run_image_job):
                app.query_one("#input-path", Input).value = str(self.inputs / "one.png")
                await pilot.click("#add-queue")
                await wait_for(first_started.is_set, pilot)
                # Queue a second job while the first is still running.
                app.query_one("#input-path", Input).value = str(self.inputs / "two.png")
                await pilot.click("#add-queue")
                await wait_for(lambda: len(app._jobs) == 2, pilot)

                # Cancel the active job through the Jobs tab button.
                tabs = app.query_one("#tabs", TabbedContent)
                await pilot.click(tabs.get_tab("tab-jobs"))
                await wait_for(
                    lambda: tabs.active == "tab-jobs" and app.query_one("#cancel-job", Button).region.width > 0,
                    pilot,
                )
                cancel_button = app.query_one("#cancel-job", Button)
                self.assertFalse(cancel_button.disabled)
                clicked = await pilot.click("#cancel-job")
                self.assertTrue(clicked)
                await wait_for(
                    lambda: all(row["status"] in ("completed", "cancelled") for row in app._jobs.values())
                    and app._active_job_id is None,
                    pilot,
                )
                await pilot.pause(0.1)

            statuses = [row["status"] for row in app._jobs.values()]
            self.assertEqual(statuses, ["cancelled", "completed"])
            self.assertEqual(calls, ["one.png", "two.png"])
            self.assertTrue(app.query_one("#cancel-job", Button).disabled)
            completed_row = [row for row in app._jobs.values() if row["status"] == "completed"][0]
            self.assertTrue(completed_row["output"].endswith("two-note.md"))

    async def test_file_browser_filters_navigates_and_multiselects(self):
        (self.inputs / "subdir").mkdir()
        (self.inputs / "notes.txt").write_text("ignore", encoding="utf-8")
        (self.inputs / "clip.mp4").write_bytes(b"video")
        app = StoryboardTUI()
        results: list = []
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            self._set_paths(app)
            screen = tui.FileBrowserScreen(self.inputs, "image")
            app.push_screen(screen, results.append)
            await pilot.pause(0.2)
            table = screen.query_one("#browser-table", DataTable)
            self.assertEqual(table.row_count, 3)
            self.assertEqual([str(table.get_row_at(i)[1]) for i in range(3)], ["subdir/", "one.png", "two.png"])

            # Enter a folder, then go back up.
            table.move_cursor(row=0)
            await pilot.pause(0.05)
            await pilot.click("#browser-activate")
            await pilot.pause(0.1)
            self.assertEqual(screen.current_dir, (self.inputs / "subdir").resolve())
            self.assertEqual(screen.query_one("#browser-table", DataTable).row_count, 0)
            await pilot.click("#browser-up")
            await pilot.pause(0.1)
            self.assertEqual(screen.current_dir, self.inputs.resolve())
            table = screen.query_one("#browser-table", DataTable)
            self.assertEqual(table.row_count, 3)

            # Select all images (folder excluded), then toggle one off and queue one.
            await pilot.click("#browser-select-all")
            await pilot.pause(0.05)
            self.assertEqual(screen.selected, {(self.inputs / "one.png").resolve(), (self.inputs / "two.png").resolve()})
            table.move_cursor(row=1)
            await pilot.pause(0.05)
            await pilot.click("#browser-activate")
            await pilot.pause(0.05)
            self.assertEqual(screen.selected, {(self.inputs / "two.png").resolve()})
            await pilot.click("#browser-queue")
            await pilot.pause(0.15)
        self.assertEqual(results, [[(self.inputs / "two.png").resolve()]])

    async def test_multi_select_local_queue_adds_each_file(self):
        app = StoryboardTUI()
        captured: list = []
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            self._set_paths(app)
            app.query_one("#job-type", Select).value = "image"
            paths = [self.inputs / "one.png", self.inputs / "two.png"]
            with mock.patch.object(jobs, "run_image_job", make_fake_image_service(self.output, captured)):
                app._enqueue_selected_paths(paths, "image")
                await wait_for(
                    lambda: len(app._jobs) == 2 and all(row["status"] == "completed" for row in app._jobs.values()),
                    pilot,
                )
                await pilot.pause(0.1)
            self.assertEqual(len(captured), 2)
            self.assertEqual(
                {Path(captured_req["request"].image_path) for captured_req in captured},
                set(paths),
            )
            self.assertEqual(app.query_one("#jobs-table", DataTable).row_count, 2)
            self.assertIn("Queued 2 job(s)", str(app.query_one("#run-message", Static).render()))

    async def test_hub_kb_batch_and_manual_publish(self):
        hub_root = self.tmp / "hub-flow"
        kb_root = self.tmp / "kb-flow"
        (hub_root / "domains" / "backend-development").mkdir(parents=True)
        (kb_root / "markdown").mkdir(parents=True)
        (kb_root / "library").mkdir(parents=True)
        captured_process: list = []
        captured_publish: list = []

        def fake_process_inbox(request, *, items=None, emit=None, cancel_event=None):
            captured_process.append((request, items))
            if emit is not None:
                emit({"event": "inbox_scan_completed", "ts": "t", "count": len(items or [])})
                for item in items or []:
                    emit({
                        "event": "inbox_item_completed",
                        "ts": "t",
                        "item": item["key"],
                        "kind": item["kind"],
                        "domain": "backend-development",
                    })
                emit({"event": "inbox_run_completed", "ts": "t", "processed": len(items or []), "domains": ["backend-development"]})
            return {
                "output_path": str(request.domains_path),
                "domains": {"backend-development": {"links": {"links": 0}, "mocs": {"mocs": []}}},
                "items": [
                    {"key": item["key"], "kind": item["kind"], "domain": "backend-development", "status": "completed"}
                    for item in (items or [])
                ],
                "processed": len(items or []),
                "failed": 0,
                "wiki_notes": len(items or []),
            }

        def fake_publish_kb(request, *, emit=None, **kwargs):
            captured_publish.append(request)
            if emit is not None:
                emit({"event": "kb_publish_started", "ts": "t"})
                emit({"event": "kb_publish_completed", "ts": "t"})
            return {
                "kb_root": str(request.kb_path),
                "notes_created": 1,
                "notes_updated": 0,
                "notes_unchanged": 0,
                "conflicts": [],
                "errors": [],
                "storyboards_copied": 1,
                "storyboards_unchanged": 0,
                "assets_copied": 0,
                "reindex": {"ran": bool(request.reindex), "ok": True},
            }

        app = StoryboardTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            self._set_inbox_paths(app, hub_root)
            app.query_one("#kb-root", Input).value = str(kb_root)
            app.query_one("#kb-reindex", Switch).value = True
            app._refresh_run_domain_options()
            await pilot.pause(0.1)
            self.assertTrue(app.query_one("#run-domain", Select).disabled)
            self.assertTrue(app.query_one("#run-publish", Switch).disabled)

            app.query_one("#run-destination", Select).value = "kb"
            await pilot.pause(0.1)
            self.assertFalse(app.query_one("#run-domain", Select).disabled)
            self.assertFalse(app.query_one("#run-publish", Switch).disabled)
            app.query_one("#run-domain", Select).value = "backend-development"
            await pilot.pause(0.1)
            app.query_one("#job-type", Select).value = "video"
            app.query_one("#input-path", Input).value = str(self.video)

            with mock.patch.object(tui.inbox_core, "process_inbox", fake_process_inbox), \
                    mock.patch.object(tui.kb_core, "publish_kb", fake_publish_kb):
                await pilot.click("#add-queue")
                await wait_for(
                    lambda: any(
                        row.get("job_type") == "hub" and row.get("status") == "completed"
                        for row in app._jobs.values()
                    ),
                    pilot,
                )
                await pilot.pause(0.1)
                self.assertEqual(len(captured_process), 1)
                process_request, process_items = captured_process[0]
                self.assertEqual(process_request.root, hub_root)
                self.assertEqual(process_request.domains_path, hub_root / "domains")
                self.assertFalse(process_request.archive)
                self.assertEqual(len(process_items), 1)
                self.assertEqual(process_items[0]["path"], self.video.resolve())
                self.assertEqual(process_items[0]["kind"], "video")
                self.assertEqual(process_items[0]["explicit_domain"], "backend-development")
                self.assertEqual(len(captured_publish), 1)
                publish_request = captured_publish[0]
                self.assertEqual(publish_request.domains, ["backend-development"])
                self.assertEqual(publish_request.kb_root, kb_root)
                self.assertTrue(publish_request.reindex)
                hub_row = next(row for row in app._jobs.values() if row.get("job_type") == "hub")
                self.assertEqual(hub_row["kind"], "Knowledge Hub + KB")
                self.assertEqual(hub_row["_hub_meta"]["domains"], ["backend-development"])
                self.assertTrue(Path(hub_row["output"]).as_posix().endswith("markdown/03-Resources/auto"))

                # Hub-only destination: no publish; can publish manually from Jobs.
                app.query_one("#run-destination", Select).value = "hub"
                await pilot.pause(0.1)
                self.assertTrue(app.query_one("#run-publish", Switch).disabled)
                app.query_one("#job-type", Select).value = "image"
                app.query_one("#input-path", Input).value = str(self.inputs / "one.png")
                await pilot.click("#add-queue")
                await wait_for(
                    lambda: sum(1 for row in app._jobs.values() if row.get("job_type") == "hub" and row.get("status") == "completed") == 2,
                    pilot,
                )
                await pilot.pause(0.1)
                self.assertEqual(len(captured_publish), 1)
                hub_rows = [(job_id, row) for job_id, row in app._jobs.items() if row.get("job_type") == "hub"]
                self.assertEqual(len(hub_rows), 2)
                second_hub_id, second_hub_row = hub_rows[-1]
                self.assertFalse(second_hub_row["_hub_meta"]["publish"])
                self.assertEqual(second_hub_row["kind"], "Knowledge Hub")

                tabs = app.query_one("#tabs", TabbedContent)
                await pilot.click(tabs.get_tab("tab-jobs"))
                await wait_for(lambda: tabs.active == "tab-jobs", pilot)
                await pilot.pause(0.1)
                jobs_table = app.query_one("#jobs-table", DataTable)
                jobs_table.move_cursor(row=list(app._jobs.keys()).index(second_hub_id))
                await pilot.pause(0.05)
                await pilot.click("#publish-job-kb")
                await wait_for(
                    lambda: any(
                        row.get("job_type") == "kb_publish" and row.get("status") == "completed"
                        for row in app._jobs.values()
                    ),
                    pilot,
                )
                await pilot.pause(0.1)
                self.assertEqual(len(captured_publish), 2)
                manual_request = captured_publish[1]
                self.assertEqual(manual_request.domains, ["backend-development"])
                self.assertEqual(manual_request.kb_root, kb_root)
                self.assertTrue(manual_request.reindex)

    async def test_build_requests_for_video_bundle_and_validation(self):
        app = StoryboardTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            self._set_paths(app)

            # Video request mirrors CLI settings.
            app.query_one("#job-type", Select).value = "video"
            app.query_one("#input-path", Input).value = str(self.video)
            app.query_one("#output-language", Select).value = "es"
            app.query_one("#model", Input).value = "provider/model"
            app.query_one("#attach", Input).value = "http://127.0.0.1:4096"
            app.query_one("#max-width", Input).value = "1024"
            app.query_one("#hash-threshold", Input).value = "7"
            app.query_one("#max-retries", Input).value = "1"
            app.query_one("#force-rechunk", Switch).value = True
            app.query_one("#whisper-model", Input).value = "tiny"
            app.query_one("#sample-fps", Input).value = "0.5"
            app.query_one("#chunk-mode", Select).value = "on"
            app.query_one("#chunk-threshold-seconds", Input).value = "60"
            app.query_one("#chunk-seconds", Input).value = "30"
            app.query_one("#chunk-overlap-seconds", Input).value = "5"
            app.query_one("#skip-prep", Switch).value = True

            job_type, request, source, stem = app._build_request_from_form()
            self.assertEqual(job_type, "video")
            self.assertEqual(source, str(self.video))
            self.assertEqual(stem, "video")
            self.assertIsInstance(request, VideoJobRequest)
            self.assertEqual(request.video_path, self.video)
            self.assertEqual(request.excluded_files, ["ignore.txt"])
            self.assertEqual(request.work_root, self.work)
            self.assertEqual(request.output_root, self.output)
            self.assertEqual(request.output_language, "es")
            self.assertEqual(request.model, "provider/model")
            self.assertEqual(request.attach, "http://127.0.0.1:4096")
            self.assertEqual(request.max_width, 1024)
            self.assertEqual(request.hash_threshold, 7)
            self.assertEqual(request.max_retries, 1)
            self.assertTrue(request.force_rechunk)
            self.assertEqual(request.whisper_model, "tiny")
            self.assertEqual(request.sample_fps, 0.5)
            self.assertEqual(request.chunk_mode, "on")
            self.assertEqual(request.chunk_threshold_sec, 60.0)
            self.assertEqual(request.chunk_sec, 30.0)
            self.assertEqual(request.overlap_sec, 5.0)
            self.assertTrue(request.skip_prep)
            self.assertEqual(request.base_instructions, Path(self.video_prompt).read_text(encoding="utf-8"))

            # Bundle request.
            app.query_one("#job-type", Select).value = "bundle"
            app.query_one("#input-path", Input).value = str(self.bundle)
            app.query_one("#filename-mode", Select).value = "source"
            app.query_one("#slug-max-length", Input).value = "40"
            job_type, request, source, stem = app._build_request_from_form()
            self.assertEqual(job_type, "bundle")
            self.assertEqual(stem, "bundle-topic")
            self.assertIsInstance(request, BundleJobRequest)
            self.assertEqual(request.bundle_dir, self.bundle)
            self.assertEqual(request.resolved_name(), "bundle-topic")
            self.assertEqual(request.image_instructions, Path(self.image_prompt).read_text(encoding="utf-8"))
            self.assertEqual(request.bundle_instructions, Path(self.bundle_prompt).read_text(encoding="utf-8"))
            self.assertEqual(request.filename_mode, "source")
            self.assertEqual(request.slug_max_length, 40)
            self.assertIsNone(request.bundle_name)

            # Invalid image path surfaces a form error and queues nothing.
            app.query_one("#job-type", Select).value = "image"
            app.query_one("#input-path", Input).value = str(self.tmp / "missing.png")
            await pilot.click("#add-queue")
            await pilot.pause()
            self.assertEqual(app._jobs, {})
            self.assertIn("Error:", str(app.query_one("#run-message", Static).render()))

    async def test_inbox_tab_scan_process_and_wiki_screen(self):
        hub_root = self.tmp / "hub"
        (hub_root / "inbox" / "backend-development" / "topic").mkdir(parents=True)
        (hub_root / "inbox" / "backend-development" / "shot.png").write_bytes(b"fake screenshot")
        (hub_root / "inbox" / "backend-development" / "topic" / "a.png").write_bytes(b"fake bundle")

        def fake_extract(item, request, item_root, emit, cancel_event):
            emit({"event": "run_started", "ts": "2026-01-01T00:00:00", "kind": item["kind"]})
            if item["kind"] == "bundle":
                items = [
                    {
                        "category": "Concept",
                        "title": f"FastAPI Topic {idx}",
                        "summary": f"Topic summary {idx}.",
                        "sub_points": [f"Point {idx}"],
                        "tags": ["fastapi"],
                    }
                    for idx in range(1, 6)
                ]
                return {"kind": "bundle", "title": "FastAPI Bundle", "items": items}
            return {
                "kind": "image",
                "title": "Dependency Injection",
                "items": [{
                    "category": "Concept",
                    "title": "Dependency Injection",
                    "summary": "Inject dependencies.",
                    "sub_points": ["Use Depends"],
                    "tags": ["fastapi"],
                }],
            }

        app = StoryboardTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            self._set_inbox_paths(app, hub_root)
            tabs = app.query_one("#tabs", TabbedContent)
            await pilot.click(tabs.get_tab("tab-inbox"))
            await wait_for(lambda: tabs.active == "tab-inbox", pilot)
            await pilot.pause(0.1)
            await pilot.click("#inbox-scan")
            await wait_for(lambda: app.query_one("#inbox-table", DataTable).row_count == 2, pilot)
            scan_summary = str(app.query_one("#inbox-summary", Static).render())
            self.assertIn("2 item(s)", scan_summary)
            self.assertIn("2 new", scan_summary)
            inbox_table = app.query_one("#inbox-table", DataTable)
            first_row = [str(cell) for cell in inbox_table.get_row_at(0)]
            self.assertIn("backend-development", " ".join(first_row))

            with mock.patch.object(inbox_core, "_extract_item", fake_extract):
                await pilot.click("#inbox-process")
                await wait_for(
                    lambda: any(
                        row.get("job_type") == "inbox" and row.get("status") == "completed"
                        for row in app._jobs.values()
                    ) and app._active_job_id is None,
                    pilot,
                )
                await pilot.pause(0.2)

                inbox_job = [row for row in app._jobs.values() if row.get("job_type") == "inbox"][0]
                self.assertEqual(inbox_job["progress"], 100)
                self.assertTrue(str(inbox_job["output"]).endswith("domains"))
                jobs_table = app.query_one("#jobs-table", DataTable)
                jobs_values = [str(cell) for cell in jobs_table.get_row_at(0)]
                self.assertIn("Inbox processor", " ".join(jobs_values))
                # Raw inputs were archived and the inbox table refreshed to zero pending items.
                self.assertFalse((hub_root / "inbox" / "backend-development" / "shot.png").exists())
                self.assertTrue((hub_root / "processed" / "backend-development" / "shot.png").is_file())
                self.assertEqual(app.query_one("#inbox-table", DataTable).row_count, 0)
                # Wiki table was refreshed with atomic notes + a MOC for the shared tag.
                wiki_table = app.query_one("#wiki-table", DataTable)
                self.assertEqual(wiki_table.row_count, 7)
                wiki_summary = str(app.query_one("#wiki-summary", Static).render())
                self.assertIn("7 note(s)", wiki_summary)
                self.assertIn("1 domain(s)", wiki_summary)
                wiki_titles = {str(note["title"]) for note in app._wiki_notes}
                self.assertIn("Dependency Injection", wiki_titles)
                self.assertIn("FastAPI Topic 1", wiki_titles)
                self.assertIn("MOC - fastapi", wiki_titles)
                # Domain filter select switches to the discovered domain.
                domain_select = app.query_one("#wiki-domain", Select)
                domain_select.value = "backend-development"
                await pilot.pause(0.1)
                self.assertEqual(str(domain_select.value), "backend-development")
                self.assertEqual(app._wiki_domain_filter, "backend-development")
                self.assertEqual(app.query_one("#wiki-table", DataTable).row_count, 7)
                await pilot.click(tabs.get_tab("tab-wiki"))
                await wait_for(lambda: tabs.active == "tab-wiki", pilot)
                await pilot.pause(0.1)
                preview = app.query_one("#wiki-preview", RichLog)
                self.assertGreaterEqual(len(preview.lines), 1)
                with mock.patch.object(tui, "open_path", return_value=True) as opened:
                    app.query_one("#wiki-table", DataTable).move_cursor(row=0)
                    await pilot.click("#wiki-open")
                    self.assertEqual(opened.call_count, 1)
                    self.assertEqual(opened.call_args[0][0].suffix, ".md")

    async def test_inbox_request_settings_and_validation(self):
        hub_root = self.tmp / "hub-settings"
        app = StoryboardTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            self._set_inbox_paths(app, hub_root)
            app.query_one("#inbox-moc-min-notes", Input).value = "4"
            app.query_one("#inbox-default-domain", Input).value = "misc"
            app.query_one("#inbox-force", Switch).value = True
            app.query_one("#inbox-archive", Switch).value = False
            app.query_one("#output-language", Select).value = "es"
            app.query_one("#sample-fps", Input).value = "0.5"
            app.query_one("#filename-mode", Select).value = "source"
            request = app._build_inbox_request()
            self.assertEqual(request.root, hub_root)
            self.assertEqual(request.inbox_path, hub_root / "inbox")
            self.assertEqual(request.processed_path, hub_root / "processed")
            self.assertEqual(request.domains_path, hub_root / "domains")
            self.assertEqual(request.shared_path, hub_root / "shared")
            self.assertEqual(request.work_path, hub_root / "work")
            self.assertEqual(request.state_path, hub_root / "state.json")
            self.assertEqual(request.moc_min_notes, 4)
            self.assertEqual(request.default_domain, "misc")
            self.assertTrue(request.force)
            self.assertFalse(request.archive)
            self.assertEqual(request.output_language, "es")
            self.assertEqual(request.sample_fps, 0.5)
            self.assertEqual(request.filename_mode, "source")
            self.assertTrue(request.quiet)
            self.assertEqual(request.video_prompt_file, Path(self.video_prompt))
            self.assertEqual(request.image_prompt_file, Path(self.image_prompt))

            app.query_one("#inbox-moc-min-notes", Input).value = "not-a-number"
            app._enqueue_inbox_job()
            self.assertEqual(app._jobs, {})
            self.assertIn("Error:", str(app.query_one("#inbox-message", Static).render()))
            app.query_one("#inbox-moc-min-notes", Input).value = "5"

            # Wiki store notes (including user notes) load into the Wiki screen and can be opened.
            store = WikiStore(hub_root / "domains")
            generated = store.upsert_note(
                "backend-development",
                title="Dependency Injection",
                summary="DI.",
                tags=["fastapi"],
            )
            custom_dir = hub_root / "domains" / "backend-development" / "wiki"
            custom_path = custom_dir / "Custom Note.md"
            custom_path.write_text("# Custom Note\n\nManual entry.\n", encoding="utf-8")
            app._refresh_wiki_tables(update_domain_options=True)
            await pilot.pause(0.1)
            self.assertEqual(app.query_one("#wiki-table", DataTable).row_count, 2)
            self.assertIn("backend-development", str(app.query_one("#wiki-summary", Static).render()))
            with mock.patch.object(tui, "open_path", return_value=True) as opened:
                app.query_one("#wiki-table", DataTable).move_cursor(row=0)
                app._open_selected_wiki_note()
                self.assertEqual(opened.call_count, 1)
                self.assertTrue(Path(opened.call_args[0][0]).is_file())
            self.assertTrue(Path(generated["path"]).is_file())

    async def test_context_tab_sync_preview_and_open(self):
        hub_root = self.tmp / "context-hub"
        store = WikiStore(hub_root / "domains")
        store.upsert_note(
            "backend-development", title="Use PostgreSQL", summary="Primary database.",
            category="Concept", tags=["baseline", "postgres"], sources=["processed/backend-development/db.mp4"],
        )
        store.upsert_note(
            "backend-development", title="Trial Redis Cache", summary="Testing cache.",
            category="Concept", tags=["experiment", "redis"], sources=["processed/backend-development/cache.png"],
        )
        store.upsert_note(
            "backend-development", title="Reject SQLite", summary="Locks under load.",
            category="Pitfall", tags=["ruled-out", "sqlite"], sources=["processed/backend-development/sqlite.png"],
        )
        store.upsert_note(
            "backend-development", title="Deploy Service", summary="Deploy steps.",
            category="Process/Workflow", key_points=["Build", "Push"],
            tags=["deployment"], sources=["processed/backend-development/deploy.mp4"],
        )
        store.upsert_note(
            "backend-development", title="Deploy Checks", summary="Deploy verification.",
            category="Instructions", key_points=["Check health"],
            tags=["deployment"], sources=["processed/backend-development/check.png"],
        )
        store.sync("backend-development")

        app = StoryboardTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            self._set_inbox_paths(app, hub_root)
            app.query_one("#context-max-lines", Input).value = "50"
            tabs = app.query_one("#tabs", TabbedContent)
            await pilot.click(tabs.get_tab("tab-context"))
            await wait_for(lambda: tabs.active == "tab-context", pilot)
            await pilot.pause(0.1)
            app._refresh_context_tables(update_domain_options=True)
            await wait_for(lambda: app.query_one("#context-sync", Button).region.width > 0, pilot)
            self.assertEqual(app._context_domain_filter, "backend-development")
            await pilot.click("#context-sync")
            await wait_for(lambda: (hub_root / "domains" / "backend-development" / "CONTEXT.md").is_file(), pilot)
            await pilot.pause(0.1)

            context_path = hub_root / "domains" / "backend-development" / "CONTEXT.md"
            context_text = context_path.read_text(encoding="utf-8")
            self.assertLessEqual(len(context_text.splitlines()), 50)
            self.assertIn("Use PostgreSQL", context_text)
            self.assertIn("Trial Redis Cache", context_text)
            self.assertIn("Reject SQLite", context_text)
            self.assertIn("skills/_staging/deployment/SKILL.md", context_text)
            self.assertTrue((hub_root / "domains" / "backend-development" / "MEMORY.md").is_file())
            summary_text = str(app.query_one("#context-summary", Static).render())
            self.assertIn("backend-development", summary_text)
            self.assertIn("staged 1", summary_text)
            preview = app.query_one("#context-preview", RichLog)
            self.assertGreaterEqual(len(preview.lines), 1)

            # Switch preview to MEMORY.md and open it via the OS helper.
            app.query_one("#context-doc", Select).value = "memory"
            await pilot.pause(0.1)
            self.assertEqual(app._context_doc_mode, "memory")
            self.assertGreaterEqual(len(preview.lines), 1)
            with mock.patch.object(tui, "open_path", return_value=True) as opened:
                await pilot.click("#context-open")
                self.assertEqual(opened.call_count, 1)
                self.assertEqual(Path(opened.call_args[0][0]).name, "MEMORY.md")

    async def test_skills_tab_review_approve_and_reject(self):
        hub_root = self.tmp / "skills-hub"
        store = WikiStore(hub_root / "domains")
        for title, source in (
            ("Deploy Service", "processed/a.mp4"),
            ("Deploy Checks", "processed/b.png"),
        ):
            store.upsert_note(
                "backend-development", title=title, summary="Deploy steps.",
                category="Instructions", key_points=["Run pipeline"],
                tags=["deployment"], sources=[source],
            )
        for title, source in (
            ("Debug With Logs", "processed/c.mp4"),
            ("Debug Reproduction", "processed/d.png"),
        ):
            store.upsert_note(
                "backend-development", title=title, summary="Debug steps.",
                category="Process/Workflow", key_points=["Read logs"],
                tags=["debugging"], sources=[source],
            )
        store.sync("backend-development")
        context_core.sync_domain_context(hub_root / "domains", "backend-development")

        app = StoryboardTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            self._set_inbox_paths(app, hub_root)
            tabs = app.query_one("#tabs", TabbedContent)
            await pilot.click(tabs.get_tab("tab-skills"))
            await wait_for(lambda: tabs.active == "tab-skills", pilot)
            await pilot.pause(0.1)
            await wait_for(lambda: app.query_one("#skills-refresh", Button).region.width > 0, pilot)
            await pilot.click("#skills-refresh")
            await wait_for(lambda: app.query_one("#skills-table", DataTable).row_count == 2, pilot)
            self.assertEqual({record["status"] for record in app._skills_records}, {"staged"})
            self.assertIn("2 staged", str(app.query_one("#skills-summary", Static).render()))

            # Preview a staged skill.
            skills_table = app.query_one("#skills-table", DataTable)
            deploy_index = next(i for i, r in enumerate(app._skills_records) if r["slug"] == "deployment")
            skills_table.move_cursor(row=deploy_index)
            await pilot.pause(0.1)
            self.assertGreaterEqual(len(app.query_one("#skills-preview", RichLog).lines), 1)

            # Approve deployment -> moves to active skills/.
            with mock.patch.object(tui, "open_path", return_value=True) as opened:
                await pilot.click("#skills-approve")
                await wait_for(
                    lambda: (hub_root / "domains" / "backend-development" / "skills" / "deployment" / "SKILL.md").is_file(),
                    pilot,
                )
                await pilot.pause(0.1)
                records = {r["slug"]: r for r in app._skills_records}
                self.assertEqual(records["deployment"]["status"], "active")
                self.assertEqual(records["debugging"]["status"], "staged")
                context_text = (hub_root / "domains" / "backend-development" / "CONTEXT.md").read_text(encoding="utf-8")
                self.assertIn("skills/deployment/SKILL.md", context_text)
                self.assertIn("Active Skills", context_text)
                # Open the selected active SKILL.md.
                active_index = next(i for i, r in enumerate(app._skills_records) if r["slug"] == "deployment")
                app.query_one("#skills-table", DataTable).move_cursor(row=active_index)
                await pilot.pause(0.1)
                await pilot.click("#skills-open")
                self.assertEqual(opened.call_count, 1)
                self.assertEqual(Path(opened.call_args[0][0]).name, "SKILL.md")

                # Reject debugging -> moves to _rejected and is not staged again.
                debug_index = next(i for i, r in enumerate(app._skills_records) if r["slug"] == "debugging")
                app.query_one("#skills-table", DataTable).move_cursor(row=debug_index)
                await pilot.pause(0.1)
                await pilot.click("#skills-reject")
                await wait_for(
                    lambda: (hub_root / "domains" / "backend-development" / "skills" / "_rejected" / "debugging" / "SKILL.md").is_file(),
                    pilot,
                )
                await pilot.pause(0.1)
                records = {r["slug"]: r for r in app._skills_records}
                self.assertEqual(records["debugging"]["status"], "rejected")
                self.assertEqual(records["deployment"]["status"], "active")
                context_text = (hub_root / "domains" / "backend-development" / "CONTEXT.md").read_text(encoding="utf-8")
                self.assertNotIn("skills/_staging/debugging/SKILL.md", context_text)
                self.assertNotIn("skills/_staging/deployment/SKILL.md", context_text)

    async def test_persisted_jobs_outputs_and_open_actions(self):
        job_dir = self.work / "_jobs"
        job_dir.mkdir(parents=True)
        persisted_output = self.output / "persisted-note.md"
        self.output.mkdir(parents=True, exist_ok=True)
        persisted_output.write_text("# Persisted\n", encoding="utf-8")
        (self.output / "storyboard.html").write_text("<html></html>", encoding="utf-8")
        state = {
            "job_id": "persisted-job-1",
            "kind": "image_note",
            "status": "completed",
            "source_file": str(self.inputs / "one.png"),
            "source_stem": "one",
            "md_path": str(persisted_output),
            "output_html": None,
            "error": None,
        }
        (job_dir / "persisted-job-1.json").write_text(json.dumps(state), encoding="utf-8")

        app = StoryboardTUI()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            self._set_paths(app)
            app._refresh_jobs_table(reload_persisted=True)
            app._refresh_outputs_table()
            await pilot.pause()

            self.assertIn("persisted-job-1", app._jobs)
            row = app._jobs["persisted-job-1"]
            self.assertEqual(row["status"], "completed")
            self.assertEqual(row["job_type"], "image")
            self.assertEqual(app.query_one("#jobs-table", DataTable).row_count, 1)
            outputs_table = app.query_one("#outputs-table", DataTable)
            self.assertEqual(outputs_table.row_count, 2)
            label = str(app.query_one("#outputs-dir-label", Static).render())
            self.assertIn("2 file(s)", label)

            # Open selected job output.
            with mock.patch.object(tui, "open_path", return_value=True) as opened:
                app.query_one("#jobs-table", DataTable).move_cursor(row=0)
                app._open_selected_job_output()
                self.assertEqual(opened.call_count, 1)
                self.assertEqual(opened.call_args[0][0], persisted_output)

                outputs_table.move_cursor(row=0)
                app._open_selected_output()
                self.assertEqual(opened.call_count, 2)
                self.assertIn(opened.call_args[0][0].suffix, (".md", ".html"))

            # Clear event log button works on empty log, and refresh actions don't crash.
            app.query_one("#tabs", TabbedContent).active = "tab-events"
            await pilot.pause()
            log = app.query_one("#event-log", RichLog)
            app._on_job_event("persisted-job-1", {"event": "run_started", "ts": "t", "source": "one.png"})
            self.assertGreaterEqual(len(log.lines), 1)
            await pilot.click("#clear-events")
            await pilot.pause()
            self.assertEqual(len(log.lines), 0)

            app.query_one("#tabs", TabbedContent).active = "tab-jobs"
            await pilot.pause()
            with mock.patch.object(jobs, "list_jobs", return_value=[state]):
                await pilot.click("#refresh-jobs")
            await pilot.pause()
            app.query_one("#tabs", TabbedContent).active = "tab-outputs"
            await pilot.pause()
            await pilot.click("#refresh-outputs")
            await pilot.pause()
            self.assertEqual(app.query_one("#outputs-table", DataTable).row_count, 2)


if __name__ == "__main__":
    unittest.main()
