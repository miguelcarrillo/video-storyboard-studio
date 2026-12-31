import io
import json
import shutil
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import pipeline.video as bs
from pipeline.events import Reporter, build_event
from pipeline.schema import (
    NORMALIZED_ITEM_FIELDS,
    NORMALIZED_SCHEMA_VERSION,
    normalize_item,
    normalized_item_from_moment,
)
from pipeline.service import (
    VideoJobRequest,
    job_events,
    job_events_path,
    job_state_path,
    list_inputs,
    list_jobs,
    list_prepared_work,
    load_job_state,
    new_job_id,
    run_job,
)


def valid_response(sec=10, title="Thing", frame="frame_0000_0010s.jpg"):
    return json.dumps({
        "video_title": "Short",
        "overall_summary": "S",
        "moments": [{
            "timestamp": bs.format_mmss(sec),
            "seconds": sec,
            "category": "Concept",
            "title": title,
            "speech_summary": "Summary.",
            "frame_file": frame,
            "selection_rationale": "r",
        }],
        "trajectory": {"key_decisions": [], "uncertainties": []},
    })


class SchemaTests(unittest.TestCase):
    def test_normalized_item_from_moment(self):
        moment = {
            "timestamp": "01:27–01:32",
            "seconds": 87.0,
            "category": "Instructions",
            "title": "Declarative YAML",
            "speech_summary": "Short takeaway.",
            "sub_points": ["Point A", "Point B"],
            "transcript_excerpt": "excerpt",
            "frame_file": "frame_0060_0095s.jpg",
            "selection_rationale": "rationale",
        }
        item = normalized_item_from_moment(moment, source="demo.mp4", language="es")
        self.assertEqual(tuple(item.keys()), NORMALIZED_ITEM_FIELDS)
        self.assertEqual(item["schema_version"], NORMALIZED_SCHEMA_VERSION)
        self.assertEqual(item["kind"], "video_moment")
        self.assertEqual(item["source"], "demo.mp4")
        self.assertEqual(item["category"], "Instructions")
        self.assertEqual(item["summary"], "Short takeaway.")
        self.assertEqual(item["sub_points"], ["Point A", "Point B"])
        self.assertEqual(item["timestamp"], "01:27–01:32")
        self.assertEqual(item["seconds"], 87.0)
        self.assertIsNone(item["captured_at"])
        self.assertEqual(item["asset"], "frame_0060_0095s.jpg")
        self.assertEqual(item["language"], "es")
        self.assertEqual(item["tags"], [])

    def test_normalize_item_image_note_and_defaults(self):
        item = normalize_item({
            "kind": "image_note",
            "source": "screenshots/setup.png",
            "category": "instructions",
            "title": "Configure the environment",
            "summary": "Install dependencies first.",
            "sub_points": ["Use a venv", "", None, "Pin versions"],
            "captured_at": "2026-12-20T10:00:00",
            "asset": "images/setup.png",
            "language": "fr",
            "tags": ["setup", "python"],
        })
        self.assertEqual(item["schema_version"], NORMALIZED_SCHEMA_VERSION)
        self.assertEqual(item["category"], "Instructions")
        self.assertEqual(item["sub_points"], ["Use a venv", "Pin versions"])
        self.assertEqual(item["tags"], ["setup", "python"])
        self.assertEqual(item["language"], "en")
        self.assertEqual(item["captured_at"], "2026-12-20T10:00:00")
        self.assertIsNone(item["timestamp"])
        self.assertIsNone(item["seconds"])

    def test_normalize_item_validation(self):
        base = {"kind": "video_moment", "source": "v.mp4", "title": "T", "summary": "S"}
        self.assertEqual(normalize_item(base)["category"], "Concept")
        with self.assertRaises(ValueError):
            normalize_item({**base, "schema_version": 99})
        with self.assertRaises(ValueError):
            normalize_item({**base, "kind": "unsupported"})
        with self.assertRaises(ValueError):
            normalize_item({**base, "source": "  "})
        with self.assertRaises(ValueError):
            normalize_item({**base, "title": ""})
        self.assertIsNone(normalize_item({**base, "seconds": "bad"})["seconds"])
        self.assertIsNone(normalize_item({**base, "seconds": True})["seconds"])
        self.assertEqual(normalize_item({**base, "seconds": "12.5"})["seconds"], 12.5)


class ReporterTests(unittest.TestCase):
    def test_reporter_callback_and_jsonl(self):
        captured = []
        reporter = Reporter(emit=captured.append, jsonl=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            reporter.event("step", value=1)
            reporter.log("hello", event="log", foo="bar")
        lines = [json.loads(line) for line in buf.getvalue().splitlines()]
        self.assertEqual([line["event"] for line in lines], ["step", "log"])
        self.assertEqual(lines[1]["message"], "hello")
        self.assertEqual(lines[1]["foo"], "bar")
        self.assertTrue(all("ts" in line for line in lines))
        self.assertEqual(captured, lines)

    def test_reporter_quiet_mode_suppresses_stdout_only(self):
        captured = []
        buf = io.StringIO()
        with redirect_stdout(buf):
            reporter = Reporter(emit=captured.append, jsonl=True, quiet=True)
            reporter.event("step", value=1)
            reporter.log("human line", event="log")
        self.assertEqual(buf.getvalue(), "")
        self.assertEqual([event["event"] for event in captured], ["step", "log"])

        captured2 = []
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            reporter2 = Reporter(emit=captured2.append, quiet=True)
            reporter2.log("human line", event="log")
            reporter2.event("silent", x=1)
        self.assertEqual(buf2.getvalue(), "")
        self.assertEqual([event["event"] for event in captured2], ["log", "silent"])

    def test_reporter_human_mode_prints_logs_not_events(self):
        captured = []
        reporter = Reporter(emit=captured.append)
        buf = io.StringIO()
        with redirect_stdout(buf):
            reporter.log("human line", event="log")
            reporter.event("silent_event", x=1)
        self.assertEqual(buf.getvalue().strip(), "human line")
        self.assertEqual([event["event"] for event in captured], ["log", "silent_event"])
        self.assertIn("ts", build_event("x"))


class CoreEventTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_events_"))
        self.valid = valid_response()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _setup(self, stem, duration=100.0):
        v_dir = self.tmp / "work" / stem
        (v_dir / "frames").mkdir(parents=True)
        (v_dir / "transcript.json").write_text(
            json.dumps([{"start": 0.0, "end": duration, "timestamp": "00:00", "text": "hello"}]),
            encoding="utf-8",
        )
        (v_dir / "candidate_frames.json").write_text(
            json.dumps([{"file": "frame_0000_0010s.jpg", "seconds": 10.0, "timestamp": "00:10", "phash_diff_from_prev": 64}]),
            encoding="utf-8",
        )
        video = self.tmp / "videos" / f"{stem}.mp4"
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"")
        return video

    def _process(self, video, **overrides):
        params = dict(
            video_path=video,
            excluded_files=[],
            work_root=self.tmp / "work",
            output_root=self.tmp / "output",
            base_instructions="BASE",
            whisper_model="base",
            device="cpu",
            sample_fps=10.0,
            hash_threshold=100,
            max_width=1280,
            model=None,
            attach=None,
            skip_prep=True,
            chunk_mode="auto",
            max_retries=0,
        )
        params.update(overrides)
        return bs.process_video(**params)

    def test_single_shot_jsonl_is_pure_json_lines(self):
        video = self._setup("single")
        buf = io.StringIO()
        with mock.patch.object(bs, "invoke_opencode", lambda *a, **k: self.valid):
            with redirect_stdout(buf):
                result = self._process(video, events_jsonl=True)
        lines = buf.getvalue().splitlines()
        events = [json.loads(line) for line in lines]  # every line must be valid JSON
        names = [event["event"] for event in events]
        for expected in ("run_started", "prep_reused", "single_shot_attempt", "single_shot_completed", "artifacts_written", "run_completed"):
            self.assertIn(expected, names)
        self.assertEqual(names[0], "run_started")
        self.assertEqual(names[-1], "run_completed")
        self.assertEqual(result["moments"], 1)
        self.assertEqual(result["stem"], "single")
        self.assertTrue(Path(result["html_path"]).exists())
        self.assertTrue(all("ts" in event for event in events))

    def test_chunked_jsonl_emits_chunk_events(self):
        video = self._setup("chunked", duration=100.0)
        buf = io.StringIO()
        with mock.patch.object(bs, "invoke_opencode", lambda *a, **k: self.valid):
            with redirect_stdout(buf):
                self._process(video, chunk_mode="on", events_jsonl=True)
        events = [json.loads(line) for line in buf.getvalue().splitlines()]
        names = [event["event"] for event in events]
        for expected in ("chunk_plan", "chunk_attempt", "chunk_completed", "run_completed"):
            self.assertIn(expected, names)

    def test_callback_receives_events_with_human_logs(self):
        video = self._setup("callback")
        received = []
        buf = io.StringIO()
        with mock.patch.object(bs, "invoke_opencode", lambda *a, **k: self.valid):
            with redirect_stdout(buf):
                self._process(video, emit=received.append)
        self.assertIn("Reusing cached transcript", buf.getvalue())
        self.assertGreater(len(received), 0)
        self.assertEqual(received[0]["event"], "run_started")
        self.assertEqual(received[-1]["event"], "run_completed")
        self.assertEqual(received[-1]["html_path"], str((self.tmp / "output" / "callback.html").resolve()))
        self.assertEqual(received[-1]["moments"], 1)

    def test_cancel_before_start_emits_run_cancelled(self):
        video = self._setup("cancelstart")
        cancel = threading.Event()
        cancel.set()
        events = []
        with mock.patch.object(bs, "invoke_opencode", lambda *a, **k: self.fail("should not call")):
            with self.assertRaises(bs.PipelineCancelled):
                self._process(video, cancel_event=cancel, emit=events.append)
        self.assertEqual(events[-1]["event"], "run_cancelled")


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_service_"))
        self.work_root = self.tmp / "work"
        self.output_root = self.tmp / "output"
        self.valid = valid_response()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _setup_video(self, stem, duration=100.0, segments=None, frames=None):
        v_dir = self.work_root / stem
        (v_dir / "frames").mkdir(parents=True)
        if segments is None:
            segments = [{"start": 0.0, "end": duration, "timestamp": "00:00", "text": "hello"}]
        if frames is None:
            frames = [{"file": "frame_0000_0010s.jpg", "seconds": 10.0, "timestamp": "00:10", "phash_diff_from_prev": 64}]
        (v_dir / "transcript.json").write_text(json.dumps(segments), encoding="utf-8")
        (v_dir / "candidate_frames.json").write_text(json.dumps(frames), encoding="utf-8")
        video = self.tmp / "videos" / f"{stem}.mp4"
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"")
        return video

    def _request(self, video, **overrides):
        params = dict(
            video_path=video,
            work_root=self.work_root,
            output_root=self.output_root,
            base_instructions="BASE",
            skip_prep=True,
            max_retries=0,
        )
        params.update(overrides)
        return VideoJobRequest(**params)

    def test_list_inputs_and_prepared_work(self):
        videos_dir = self.tmp / "videos"
        videos_dir.mkdir(parents=True)
        for name in ("b.mkv", "a.MP4", "notes.txt"):
            (videos_dir / name).write_bytes(b"")
        (videos_dir / "subdir").mkdir()
        self.assertEqual([p.name for p in list_inputs(videos_dir)], ["a.MP4", "b.mkv"])
        self.assertEqual(list_inputs(self.tmp / "missing"), [])

        self._setup_video("one")
        (self.work_root / "notready").mkdir(parents=True)
        (self.work_root / "_jobs").mkdir(parents=True)
        self.assertEqual([p.name for p in list_prepared_work(self.work_root)], ["one"])
        self.assertEqual(list_prepared_work(self.tmp / "missing"), [])

    def test_run_job_persists_state_events_and_result(self):
        video = self._setup_video("job1")
        request = self._request(video, output_language="es")
        received = []
        with mock.patch.object(bs, "invoke_opencode", lambda *a, **k: self.valid):
            result = run_job(request, job_id="job-test-1", emit=received.append)
        self.assertEqual(result["stem"], "job1")
        self.assertEqual(result["job_id"], "job-test-1")
        self.assertEqual(result["moments"], 1)
        self.assertEqual(result["output_language"], "es")
        self.assertTrue(Path(result["html_path"]).exists())

        state_path = job_state_path(self.work_root, "job-test-1")
        self.assertTrue(state_path.exists())
        state = load_job_state(self.work_root, "job-test-1")
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["job_id"], "job-test-1")
        self.assertEqual(state["moments"], 1)
        self.assertEqual(state["output_html"], result["html_path"])
        self.assertEqual(state["storyboard_path"], result["storyboard_path"])
        self.assertEqual(state["trajectory_path"], result["trajectory_path"])
        self.assertTrue(state["started_at"] and state["finished_at"] and state["created_at"])
        self.assertEqual(state["request"]["output_language"], "es")
        self.assertEqual(load_job_state(self.work_root, "job-test-1"), state)
        self.assertEqual([job["job_id"] for job in list_jobs(self.work_root)], ["job-test-1"])

        events_file = job_events_path(self.work_root, "job-test-1")
        self.assertTrue(events_file.exists())
        file_events = job_events(self.work_root, "job-test-1")
        self.assertEqual(file_events, received)
        self.assertEqual(file_events[-1]["event"], "job_completed")
        self.assertEqual(file_events[-1]["job_id"], "job-test-1")
        self.assertEqual(file_events[-1]["status"], "completed")
        self.assertIn("run_started", [event["event"] for event in file_events])

        # Default job IDs are slugged and unique.
        self.assertNotEqual(new_job_id("My Video!"), new_job_id("My Video!"))
        self.assertIn("my-video", new_job_id("My Video!"))

    def test_run_job_failure_persists_failed_state(self):
        video = self._setup_video("jobfail")
        with mock.patch.object(bs, "invoke_opencode", lambda *a, **k: "not json"):
            with self.assertRaises(RuntimeError):
                run_job(self._request(video, chunk_mode="off"), job_id="job-fail-1")
        state = load_job_state(self.work_root, "job-fail-1")
        self.assertEqual(state["status"], "failed")
        self.assertIn("valid storyboard JSON", state["error"])
        self.assertTrue(state["finished_at"])
        events = job_events(self.work_root, "job-fail-1")
        names = [event["event"] for event in events]
        self.assertIn("run_failed", names)
        self.assertEqual(events[-1]["event"], "job_failed")

    def test_run_job_cancels_between_chunks(self):
        video = self._setup_video(
            "jobcancel",
            segments=[
                {"start": 0.0, "end": 5.0, "timestamp": "00:00", "text": "first"},
                {"start": 590.0, "end": 620.0, "timestamp": "09:50", "text": "second"},
            ],
            frames=[
                {"file": "frame_0000_0010s.jpg", "seconds": 10.0, "timestamp": "00:10", "phash_diff_from_prev": 64},
                {"file": "frame_0001_0590s.jpg", "seconds": 590.0, "timestamp": "09:50", "phash_diff_from_prev": 64},
            ],
        )
        cancel_event = threading.Event()
        calls = []

        def fake_invoke(prompt, run_dir, workdir, model, attach, **kwargs):
            calls.append(prompt)
            cancel_event.set()
            return self.valid  # moment frame frame_0000_0010s.jpg is valid in the full frame set

        request = self._request(video, chunk_mode="on", chunk_sec=600.0, overlap_sec=20.0, max_workers=1)
        with mock.patch.object(bs, "invoke_opencode", fake_invoke):
            with self.assertRaises(bs.PipelineCancelled):
                run_job(request, job_id="job-cancel-1", cancel_event=cancel_event)

        self.assertEqual(len(calls), 1)  # second window was never sent to OpenCode
        self.assertTrue((self.work_root / "jobcancel" / "chunks" / "chunk_01_0000-1000.json").exists())
        state = load_job_state(self.work_root, "job-cancel-1")
        self.assertEqual(state["status"], "cancelled")
        self.assertIn("cancel", state["error"].lower())
        names = [event["event"] for event in job_events(self.work_root, "job-cancel-1")]
        self.assertIn("run_cancelled", names)
        self.assertEqual(names[-1], "job_cancelled")

    def test_run_job_pre_cancelled_and_events_jsonl(self):
        video = self._setup_video("jobpre")
        cancel_event = threading.Event()
        cancel_event.set()
        with mock.patch.object(bs, "invoke_opencode", lambda *a, **k: self.fail("should not call")):
            with self.assertRaises(bs.PipelineCancelled):
                run_job(self._request(video), job_id="job-pre-1", cancel_event=cancel_event)
        self.assertEqual(load_job_state(self.work_root, "job-pre-1")["status"], "cancelled")

        video2 = self._setup_video("jobjsonl")
        buf = io.StringIO()
        with mock.patch.object(bs, "invoke_opencode", lambda *a, **k: self.valid):
            with redirect_stdout(buf):
                run_job(self._request(video2), job_id="job-jsonl-1", events_jsonl=True)
        lines = [json.loads(line) for line in buf.getvalue().splitlines()]
        names = [line["event"] for line in lines]
        self.assertEqual(names[-1], "job_completed")
        self.assertIn("run_completed", names)


if __name__ == "__main__":
    unittest.main()
