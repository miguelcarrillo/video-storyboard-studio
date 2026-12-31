import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import pipeline.video as bs


def moment(sec, title, ff, **extra):
    data = {
        "timestamp": bs.format_mmss(sec),
        "seconds": sec,
        "category": "Concept",
        "title": title,
        "speech_summary": f"Summary for {title}.",
        "frame_file": ff,
        "selection_rationale": "rationale",
    }
    data.update(extra)
    return data


class ChunkedCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_cache_"))
        self.v_dir = self.tmp / "work" / "longvid"
        self.frames_dir = self.v_dir / "frames"
        self.frames_dir.mkdir(parents=True)
        self.transcript = [
            {"start": 0, "end": 5, "timestamp": "00:00", "text": "intro"},
            {"start": 590, "end": 600, "timestamp": "09:50", "text": "yaml manifests"},
            {"start": 700, "end": 710, "timestamp": "11:40", "text": "services"},
            {"start": 1400, "end": 1410, "timestamp": "23:20", "text": "outro concept"},
        ]
        self.frames = [
            {"file": "frame_0000_0000s.jpg", "seconds": 0.0, "timestamp": "00:00", "phash_diff_from_prev": 64},
            {"file": "frame_0001_0590s.jpg", "seconds": 590.0, "timestamp": "09:50", "phash_diff_from_prev": 10},
            {"file": "frame_0002_0700s.jpg", "seconds": 700.0, "timestamp": "11:40", "phash_diff_from_prev": 10},
            {"file": "frame_0003_1400s.jpg", "seconds": 1400.0, "timestamp": "23:20", "phash_diff_from_prev": 10},
        ]
        self.valid_frames = {f["file"] for f in self.frames}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_fake_invoke(self, calls):
        def fake_invoke(prompt, run_dir, workdir, model, attach, **kwargs):
            calls.append(prompt)
            payload = json.loads(prompt.split("INPUT DATA:\n", 1)[1])
            window = payload.get("time_window")
            self.assertIsNotNone(window)
            start = window["start_sec"]
            if start == 0.0:
                return json.dumps({
                    "video_title": "Long Video",
                    "overall_summary": "Part one.",
                    "moments": [
                        moment(0, "Intro Concept", "frame_0000_0000s.jpg"),
                        moment(590, "YAML Deployment Manifests", "frame_0001_0590s.jpg"),
                    ],
                    "trajectory": {"key_decisions": ["d1"], "uncertainties": []},
                })
            if start == 580.0:
                return json.dumps({
                    "video_title": "Long Video",
                    "overall_summary": "Part two.",
                    "moments": [
                        moment(592, "YAML deployment manifests", "frame_0001_0590s.jpg"),
                        moment(700, "Services", "frame_0002_0700s.jpg", sub_points=["a", "b"]),
                    ],
                    "trajectory": {"key_decisions": ["d2"], "uncertainties": ["u2"]},
                })
            return json.dumps({
                "video_title": "Long Video",
                "overall_summary": "Part three.",
                "moments": [
                    moment(1400, "Outro Concept", "frames/frame_0003_1400s.jpg", timestamp="23:20–23:30"),
                ],
                "trajectory": {"key_decisions": [], "uncertainties": []},
            })
        return fake_invoke

    def _run(self, **overrides):
        params = dict(
            stem="longvid",
            video_name="longvid.mp4",
            frames_dir=self.frames_dir,
            v_dir=self.v_dir,
            excluded_files=["x.txt"],
            transcript=self.transcript,
            frames=self.frames,
            valid_frames=self.valid_frames,
            base_instructions="BASE",
            chunk_sec=600.0,
            overlap_sec=20.0,
            model=None,
            attach=None,
            max_retries=0,
            output_language="en",
            force_rechunk=False,
        )
        params.update(overrides)
        return bs.run_chunked(**params)

    def test_chunked_run_slices_caches_and_merges(self):
        calls = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls)):
            sb, tr = self._run()
        self.assertEqual(len(calls), 3)
        self.assertTrue(all("TIME-WINDOW MODE" in c for c in calls))
        p1 = json.loads(calls[0].split("INPUT DATA:\n", 1)[1])
        self.assertEqual([s["text"] for s in p1["transcript_segments"]], ["intro", "yaml manifests"])
        self.assertEqual([f["file"] for f in p1["candidate_frames"]], ["frame_0000_0000s.jpg", "frame_0001_0590s.jpg"])
        p2 = json.loads(calls[1].split("INPUT DATA:\n", 1)[1])
        self.assertEqual(p2["time_window"]["window_label"], "09:40 - 19:40")
        self.assertEqual(p2["time_window"]["chunk_index"], 2)
        self.assertEqual(p2["time_window"]["total_chunks"], 3)

        self.assertEqual(sb["video_title"], "Long Video")
        self.assertEqual(sb["overall_summary"], "Part one. Part two. Part three.")
        self.assertEqual([c["chunk"] for c in sb["chunk_summaries"]], [
            "chunk_01_0000-1000", "chunk_02_0940-1940", "chunk_03_1920-2330",
        ])
        self.assertEqual([m["seconds"] for m in sb["moments"]], [0, 590, 700, 1400])
        self.assertEqual(sb["moments"][2]["sub_points"], ["a", "b"])
        self.assertEqual(sb["moments"][3]["timestamp"], "23:20–23:30")
        self.assertEqual(sb["moments"][3]["frame_file"], "frame_0003_1400s.jpg")
        self.assertIn("Deduplicated 1 overlapping boundary moment(s) across time windows.", tr["key_decisions"])
        self.assertEqual(tr["sources_used"][-1], "time_windows (3 chunks)")

        meta_path = self.v_dir / "chunks" / "chunk_01_0000-1000.meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        self.assertEqual(meta["pipeline_version"], bs.PIPELINE_VERSION)
        self.assertEqual(meta["output_language"], "en")
        self.assertEqual(meta["cache_version"], bs.CHUNK_CACHE_VERSION)
        self.assertEqual(meta["window"]["label"], "chunk_01_0000-1000")
        self.assertEqual(len(meta["fingerprint"]), 64)
        self.assertTrue(meta["created_at"])
        self.assertTrue((self.v_dir / "chunks" / "chunk_01_0000-1000.json").exists())
        self.assertTrue((self.v_dir / "chunks" / "chunk_02_0940-1940_raw_attempt_0.txt").exists())

    def test_cache_reused_when_fingerprint_matches(self):
        calls = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls)):
            sb1, _ = self._run()
        self.assertEqual(len(calls), 3)

        calls2 = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls2)):
            sb2, _ = self._run()
        self.assertEqual(calls2, [])
        self.assertEqual(sb2, sb1)

    def test_changed_prompt_invalidates_cache(self):
        calls = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls)):
            self._run()
        calls2 = []
        buf = io.StringIO()
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls2)):
            with redirect_stdout(buf):
                self._run(base_instructions="BASE v2")
        self.assertEqual(len(calls2), 3)
        self.assertIn("Cache stale", buf.getvalue())
        meta = json.loads((self.v_dir / "chunks" / "chunk_01_0000-1000.meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["prompt_sha256"], bs.hashlib.sha256(b"BASE v2").hexdigest())

    def test_changed_language_invalidates_cache_and_localizes_prompt(self):
        calls = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls)):
            self._run()
        calls2 = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls2)):
            self._run(output_language="es")
        self.assertEqual(len(calls2), 3)
        self.assertTrue(all("OUTPUT LANGUAGE (Spanish / Español)" in c for c in calls2))
        meta = json.loads((self.v_dir / "chunks" / "chunk_01_0000-1000.meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["output_language"], "es")

    def test_changed_model_invalidates_cache(self):
        calls = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls)):
            self._run()
        calls2 = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls2)):
            self._run(model="other/model")
        self.assertEqual(len(calls2), 3)

    def test_force_rechunk_ignores_matching_cache(self):
        calls = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls)):
            self._run()
        calls2 = []
        buf = io.StringIO()
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls2)):
            with redirect_stdout(buf):
                self._run(force_rechunk=True)
        self.assertEqual(len(calls2), 3)
        self.assertIn("--force-rechunk: ignoring cached", buf.getvalue())

    def test_legacy_cache_without_meta_is_regenerated(self):
        calls = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls)):
            self._run()
        for meta_path in (self.v_dir / "chunks").glob("*.meta.json"):
            meta_path.unlink()
        calls2 = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls2)):
            self._run()
        self.assertEqual(len(calls2), 3)
        self.assertEqual(len(list((self.v_dir / "chunks").glob("*.meta.json"))), 3)

    def test_missing_meta_for_one_chunk_regenerates_only_that_chunk(self):
        calls = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls)):
            self._run()
        (self.v_dir / "chunks" / "chunk_01_0000-1000.meta.json").unlink()
        calls2 = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls2)):
            self._run()
        self.assertEqual(len(calls2), 1)
        self.assertTrue((self.v_dir / "chunks" / "chunk_01_0000-1000.meta.json").exists())

    def test_corrupt_matching_cache_is_regenerated(self):
        calls = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls)):
            self._run()
        (self.v_dir / "chunks" / "chunk_01_0000-1000.json").write_text("{broken", encoding="utf-8")
        calls2 = []
        buf = io.StringIO()
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls2)):
            with redirect_stdout(buf):
                sb, _ = self._run()
        self.assertEqual(len(calls2), 1)
        self.assertIn("Cached chunk_01_0000-1000 invalid", buf.getvalue())
        self.assertEqual(len(sb["moments"]), 4)

    def test_empty_duration_window_does_not_crash(self):
        empty_v = self.tmp / "work" / "emptyvid"
        empty_v.mkdir(parents=True)
        calls = []
        with mock.patch.object(bs, "invoke_opencode", self._make_fake_invoke(calls)):
            sb, tr = bs.run_chunked(
                stem="emptyvid", video_name="emptyvid.mp4", frames_dir=empty_v / "frames", v_dir=empty_v,
                excluded_files=[], transcript=[], frames=[], valid_frames=set(), base_instructions="B",
                chunk_sec=600.0, overlap_sec=20.0, model=None, attach=None, max_retries=0,
            )
        self.assertEqual(calls, [])
        self.assertEqual(sb["moments"], [])
        self.assertEqual(sb["overall_summary"], "")
        self.assertEqual(sb["chunk_summaries"], [])
        self.assertEqual(tr["sources_used"][-1], "time_windows (0 chunks)")


class ProcessVideoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_process_"))
        self.valid_response = json.dumps({
            "video_title": "Short",
            "overall_summary": "S",
            "moments": [{
                "timestamp": "00:10",
                "seconds": 10,
                "category": "Concept",
                "title": "Thing",
                "speech_summary": "Summary.",
                "frame_file": "frame_0000_0010s.jpg",
                "selection_rationale": "r",
            }],
            "trajectory": {"key_decisions": [], "uncertainties": []},
        })

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _setup_video(self, stem, duration=100.0):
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
            chunk_threshold_sec=900.0,
            chunk_sec=600.0,
            overlap_sec=20.0,
            max_retries=0,
        )
        params.update(overrides)
        return bs.process_video(**params)

    def test_auto_short_single_shot_and_provenance(self):
        video = self._setup_video("short1")
        calls = []

        def fake(prompt, run_dir, workdir, model, attach, **kwargs):
            calls.append(prompt)
            return self.valid_response

        with mock.patch.object(bs, "invoke_opencode", fake):
            self._process(video, output_language="es")
        self.assertEqual(len(calls), 1)
        self.assertIn("OUTPUT LANGUAGE (Spanish / Español)", calls[0])
        self.assertNotIn("TIME-WINDOW MODE", calls[0])
        self.assertFalse((self.tmp / "work" / "short1" / "chunks").exists())
        traj = json.loads((self.tmp / "work" / "short1" / "trajectory.json").read_text(encoding="utf-8"))
        self.assertEqual(traj["pipeline_version"], bs.PIPELINE_VERSION)
        self.assertEqual(traj["output_language"], "es")
        self.assertEqual(traj["prompt_sha256"], bs.hashlib.sha256(b"BASE").hexdigest())
        self.assertEqual(traj["chunk_mode"], "auto")
        self.assertIn("model", traj)
        html = (self.tmp / "output" / "short1.html").read_text(encoding="utf-8")
        self.assertIn('<html lang="es">', html)
        self.assertIn("Imprimir / Guardar PDF", html)
        self.assertIn("frames/frame_0000_0010s.jpg", html)

    def test_auto_short_failure_falls_back_to_chunked_with_cache_meta(self):
        video = self._setup_video("short2")
        calls = []

        def flaky(prompt, run_dir, workdir, model, attach, **kwargs):
            calls.append(prompt)
            if "TIME-WINDOW MODE" in prompt:
                return self.valid_response
            return "not valid json"

        with mock.patch.object(bs, "invoke_opencode", flaky):
            self._process(video, max_retries=1)
        self.assertEqual(len(calls), 3)
        self.assertIn("TIME-WINDOW MODE", calls[2])
        chunks = self.tmp / "work" / "short2" / "chunks"
        self.assertTrue((chunks / "chunk_01_0000-0140.json").exists())
        self.assertTrue((chunks / "chunk_01_0000-0140.meta.json").exists())
        traj = json.loads((self.tmp / "work" / "short2" / "trajectory.json").read_text(encoding="utf-8"))
        self.assertIn("time_windows (1 chunks)", traj["sources_used"])

    def test_chunk_mode_on_goes_straight_to_chunked(self):
        video = self._setup_video("short3")
        calls = []

        def fake(prompt, run_dir, workdir, model, attach, **kwargs):
            calls.append(prompt)
            return self.valid_response

        with mock.patch.object(bs, "invoke_opencode", fake):
            self._process(video, chunk_mode="on")
        self.assertEqual(len(calls), 1)
        self.assertIn("TIME-WINDOW MODE", calls[0])

    def test_chunk_mode_off_failure_raises(self):
        video = self._setup_video("short4")
        with mock.patch.object(bs, "invoke_opencode", lambda *a, **k: "bad"):
            with self.assertRaises(RuntimeError) as ctx:
                self._process(video, chunk_mode="off")
        self.assertIn("Could not produce valid storyboard JSON", str(ctx.exception))

    def test_missing_opencode_propagates(self):
        video = self._setup_video("short5")

        def missing(*a, **k):
            raise FileNotFoundError("Could not find 'opencode' on PATH.")

        with mock.patch.object(bs, "invoke_opencode", missing):
            with self.assertRaises(FileNotFoundError):
                self._process(video, chunk_mode="auto")


if __name__ == "__main__":
    unittest.main()
