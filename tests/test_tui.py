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

from pipeline import service as jobs
from pipeline import tui
from pipeline.errors import PipelineCancelled
from pipeline.service import BundleJobRequest, ImageJobRequest, VideoJobRequest
from pipeline.tui import StoryboardTUI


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
