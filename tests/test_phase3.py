import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

import pipeline.bundle as bundle
import pipeline.images as images
import pipeline.kb_publish as kb_publish
import pipeline.video as video
from pipeline import config as config_module
from pipeline import context, errors, inbox, naming, parallel, schema, service, workspace
from pipeline.cli import build_parser as cli_parser, config_from_args
from pipeline.events import EVENT_NAMES
from pipeline.opencode import extract_json_object, invoke_opencode
from pipeline.render_md import render_storyboard_markdown
from pipeline.wiki import WikiStore


def _make_image(path: Path, variant: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (120, 80), (245, 245, 245))
    draw = ImageDraw.Draw(im)
    if variant == 0:
        draw.rectangle((10, 10, 60, 50), fill=(80, 160, 90))
    elif variant == 1:
        draw.ellipse((20, 10, 100, 70), fill=(200, 80, 40))
    else:
        for i in range(0, 120, 12):
            draw.rectangle((i, 0, i + 6, 80), fill=(i % 255, 40, 200 - i % 180))
    im.save(path)


def _analysis_result() -> dict:
    return {
        "note_title": "Note",
        "items": [schema.normalize_item({
            "kind": "image_note",
            "source": "image.png",
            "category": "Concept",
            "title": "A takeaway",
            "summary": "Summary text.",
        })],
        "trajectory": {"sources_used": ["image"], "sources_ignored": [], "key_decisions": [], "uncertainties": []},
        "cache_hit": False,
    }


class StructureContractTests(unittest.TestCase):
    def test_pipeline_modules_do_not_import_the_root_shim(self):
        root = Path(__file__).resolve().parent.parent / "pipeline"
        for path in root.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("import build_storyboard", text, path.name)
            self.assertNotIn("from build_storyboard", text, path.name)

    def test_root_shim_stays_thin_and_reexports_video_api(self):
        import build_storyboard as shim
        self.assertTrue(hasattr(shim, "process_video"))
        self.assertTrue(hasattr(shim, "render_storyboard_html"))
        self.assertTrue(hasattr(shim, "main"))
        lines = Path(shim.__file__).read_text(encoding="utf-8").splitlines()
        self.assertLess(len(lines), 120)

    def test_dead_code_is_gone(self):
        import pipeline.bridges as bridges
        self.assertFalse(hasattr(bridges, "bridge_paths_for_domain"))
        self.assertFalse(hasattr(context, "memory_for_prompt"))
        self.assertFalse(hasattr(WikiStore, "sync_all"))
        self.assertFalse(hasattr(schema, "REQUIRED_FIELDS"))
        self.assertFalse(hasattr(service, "run_video"))
        self.assertFalse(hasattr(service, "job_status"))
        self.assertFalse((Path(__file__).resolve().parent.parent / "run_agent.py").exists())

    def test_cli_has_unified_defaults_and_max_retries(self):
        args = cli_parser().parse_args(["--inputs-dir", "videos"])
        config = config_from_args(args)
        defaults = config_module.PipelineConfig()
        self.assertEqual(config.sample_fps, defaults.sample_fps)
        self.assertEqual(config.hash_threshold, defaults.hash_threshold)
        self.assertEqual(config.max_retries, defaults.max_retries)
        self.assertEqual(config.max_workers, defaults.max_workers)
        self.assertEqual(config.sample_fps, 1.0)
        self.assertEqual(config.hash_threshold, 5)
        self.assertEqual(config.max_retries, 2)
        self.assertEqual(config.max_workers, 4)
        # The parser accepts --max-retries and --max-workers.
        parsed = cli_parser().parse_args(["--inputs-dir", "videos", "--max-retries", "0", "--max-workers", "2"])
        self.assertEqual(parsed.max_retries, 0)
        self.assertEqual(parsed.max_workers, 2)

    def test_service_requests_from_config(self):
        config = config_module.PipelineConfig(
            work_dir=Path("w"), output_dir=Path("o"), sample_fps=2.5,
            hash_threshold=9, max_retries=1, max_workers=3, output_language="es",
        )
        video_req = service.VideoJobRequest.from_config(config, video_path=Path("v.mp4"))
        image_req = service.ImageJobRequest.from_config(config, image_path=Path("i.png"))
        bundle_req = service.BundleJobRequest.from_config(config, bundle_dir=Path("b"))
        self.assertEqual((video_req.sample_fps, video_req.hash_threshold, video_req.max_retries, video_req.max_workers), (2.5, 9, 1, 3))
        self.assertEqual(image_req.output_language, "es")
        self.assertEqual(image_req.max_retries, 1)
        self.assertEqual(bundle_req.max_workers, 3)


class ErrorTaxonomyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_phase3_err_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_taxonomy_categories(self):
        self.assertTrue(errors.is_retryable(errors.RetryableError("x")))
        self.assertTrue(errors.is_retryable(errors.OpenCodeTimeoutError("x")))
        self.assertTrue(errors.is_retryable(errors.ValidationRepairError("x")))
        self.assertFalse(errors.is_retryable(errors.FatalError("x")))
        self.assertFalse(errors.is_retryable(TypeError("x")))
        self.assertTrue(issubclass(errors.ValidationRepairError, ValueError))
        self.assertTrue(issubclass(errors.OpenCodeError, RuntimeError))

    def test_video_programming_error_is_not_retried(self):
        calls = []

        def boom(*args, **kwargs):
            calls.append(1)
            raise KeyError("validator bug")

        v_dir = self.tmp / "video"
        frames_dir = v_dir / "frames"
        frames_dir.mkdir(parents=True)
        with mock.patch.object(video, "invoke_opencode", boom):
            with self.assertRaises(KeyError):
                video.run_single_shot(
                    stem="v", video_name="v.mp4", frames_dir=frames_dir, v_dir=v_dir,
                    excluded_files=[], transcript=[], frames=[], valid_frames=set(),
                    base_instructions="BASE", model=None, attach=None, max_retries=3,
                )
        self.assertEqual(len(calls), 1)

    def test_video_retryable_error_is_retried(self):
        calls = []

        def flaky(*args, **kwargs):
            calls.append(1)
            raise errors.OpenCodeError("transient")

        v_dir = self.tmp / "video2"
        frames_dir = v_dir / "frames"
        frames_dir.mkdir(parents=True)
        with mock.patch.object(video, "invoke_opencode", flaky):
            with self.assertRaises(errors.RetryableError):
                video.run_single_shot(
                    stem="v", video_name="v.mp4", frames_dir=frames_dir, v_dir=v_dir,
                    excluded_files=[], transcript=[], frames=[], valid_frames=set(),
                    base_instructions="BASE", model=None, attach=None, max_retries=2,
                )
        self.assertEqual(len(calls), 3)

    def test_image_programming_error_is_not_retried(self):
        path = self.tmp / "one.png"
        _make_image(path)
        record = images.make_image_record(path)
        calls = []

        def boom(*args, **kwargs):
            calls.append(1)
            raise TypeError("bug in caller")

        with mock.patch.object(images, "invoke_opencode", boom):
            with self.assertRaises(TypeError):
                images.analyze_image(record, self.tmp / "items", "RULES", max_retries=3)
        self.assertEqual(len(calls), 1)

    def test_bundle_programming_error_is_not_retried(self):
        bundle_dir = self.tmp / "bundle"
        _make_image(bundle_dir / "a.png", 0)
        _make_image(bundle_dir / "b.png", 1)
        calls = []

        def analyze(record, *args, **kwargs):
            return {
                "note_title": "Note",
                "items": [schema.normalize_item({
                    "kind": "image_note", "source": record["source"],
                    "category": "Concept", "title": "T", "summary": "S",
                })],
                "trajectory": {},
                "cache_hit": False,
            }

        def boom(*args, **kwargs):
            calls.append(1)
            raise AttributeError("bug in merge")

        with mock.patch.object(bundle, "analyze_image", analyze), mock.patch.object(bundle, "invoke_opencode", boom):
            with self.assertRaises(AttributeError):
                bundle.run_bundle_job(
                    bundle_dir, bundle_name="b", work_root=self.tmp / "work",
                    output_root=self.tmp / "out", image_instructions="I",
                    bundle_instructions="B", max_retries=3,
                )
        self.assertEqual(len(calls), 1)


class OpenCodeProcessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_opencode_"))
        self.workdir = self.tmp / "wd"
        self.workdir.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fake_exe(self, py_body: str) -> Path:
        script = self.tmp / "fake_opencode.py"
        script.write_text(py_body, encoding="utf-8")
        if os.name == "nt":
            cmd = self.tmp / "opencode.cmd"
            cmd.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
            return cmd
        exe = self.tmp / "opencode"
        exe.write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        exe.chmod(0o755)
        return exe

    def test_success_and_invalid_json(self):
        exe = self._fake_exe('print(\'{"ok": true}\', end="")\n')
        with mock.patch("pipeline.opencode.shutil.which", return_value=str(exe)):
            out = invoke_opencode("prompt", self.tmp / "run", self.workdir, None, None, timeout=10)
        self.assertEqual(json.loads(out), {"ok": True})
        with self.assertRaises(errors.ValidationRepairError):
            extract_json_object("not json")
        exe_bad = self._fake_exe('import sys; sys.exit(3)\n')
        with mock.patch("pipeline.opencode.shutil.which", return_value=str(exe_bad)):
            with self.assertRaises(errors.OpenCodeError):
                invoke_opencode("prompt", self.tmp / "run2", self.workdir, None, None, timeout=10)

    def test_timeout_kills_hung_process(self):
        exe = self._fake_exe("import time; time.sleep(30)\n")
        started = time.monotonic()
        with mock.patch("pipeline.opencode.shutil.which", return_value=str(exe)):
            with self.assertRaises(errors.OpenCodeTimeoutError):
                invoke_opencode("prompt", self.tmp / "run", self.workdir, None, None, timeout=0.5)
        self.assertLess(time.monotonic() - started, 10)

    def test_parallel_calls_sharing_run_dir_keep_distinct_prompts(self):
        exe = self._fake_exe(
            "import json, sys, time\n"
            "from pathlib import Path\n"
            "arg = sys.argv[-1]\n"
            "prompt_path = Path(arg.split(' in ', 1)[1])\n"
            "time.sleep(0.3)\n"
            "print(json.dumps({'prompt': prompt_path.read_text(encoding='utf-8')}), end='')\n"
        )
        run_dir = self.tmp / "shared-run"
        results: dict[int, str] = {}
        errors_seen: list[BaseException] = []
        barrier = threading.Barrier(3)

        def worker(index: int) -> None:
            try:
                barrier.wait(timeout=5)
                out = invoke_opencode(f"PROMPT_{index}", run_dir, self.workdir, None, None, timeout=20)
                results[index] = json.loads(out)["prompt"]
            except BaseException as exc:  # noqa: BLE001
                errors_seen.append(exc)

        with mock.patch("pipeline.opencode.shutil.which", return_value=str(exe)):
            threads = [threading.Thread(target=worker, args=(i,)) for i in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=20)

        self.assertEqual(errors_seen, [])
        self.assertEqual(results, {i: f"PROMPT_{i}" for i in range(3)})
        prompt_files = sorted(run_dir.glob("prompt_*.md"))
        self.assertEqual(len(prompt_files), 3)
        self.assertEqual(
            {p.read_text(encoding="utf-8") for p in prompt_files},
            {f"PROMPT_{i}" for i in range(3)},
        )

    def test_cancel_kills_running_process(self):
        exe = self._fake_exe("import time; time.sleep(30)\n")
        cancel = threading.Event()

        def trigger():
            time.sleep(0.4)
            cancel.set()

        timer = threading.Thread(target=trigger, daemon=True)
        timer.start()
        started = time.monotonic()
        try:
            with mock.patch("pipeline.opencode.shutil.which", return_value=str(exe)):
                with self.assertRaises(errors.PipelineCancelled):
                    invoke_opencode(
                        "prompt", self.tmp / "run", self.workdir, None, None,
                        timeout=20, cancel_event=cancel,
                    )
        finally:
            timer.join(timeout=2)
        self.assertLess(time.monotonic() - started, 10)


class ParallelismTests(unittest.TestCase):
    def test_run_ordered_is_bounded_and_preserves_order(self):
        active = 0
        peak = 0
        lock = threading.Lock()

        def work(item):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            return item * 2

        result = parallel.run_ordered(range(6), work, max_workers=2)
        self.assertEqual(result, [0, 2, 4, 6, 8, 10])
        self.assertEqual(peak, 2)

    def test_image_extraction_parallel_bounded_and_ordered(self):
        tmp = Path(tempfile.mkdtemp(prefix="sb_test_par_img_"))
        try:
            inputs = tmp / "inputs"
            paths = []
            for idx in range(3):
                path = inputs / f"{idx}.png"
                _make_image(path, idx)
                paths.append(path)
            active = 0
            peak = 0
            lock = threading.Lock()

            def fake_analyze(record, item_dir, base_instructions, **kwargs):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.08)
                with lock:
                    active -= 1
                result = _analysis_result()
                result["source"] = record["source"]
                result["captured_at"] = record.get("captured_at", "")
                result["image_path"] = str(Path(item_dir) / "image.jpg")
                result["item_dir"] = str(item_dir)
                return result

            with mock.patch.object(images, "analyze_image", fake_analyze):
                results = images.run_image_inputs(
                    paths, source_root=inputs, work_root=tmp / "work", output_root=tmp / "out",
                    base_instructions="RULES", max_retries=0, max_workers=2, quiet=True,
                )
            self.assertEqual([r["source"] for r in results], ["0.png", "1.png", "2.png"])
            self.assertLessEqual(peak, 2)
            self.assertGreaterEqual(peak, 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_chunk_windows_parallel_bounded(self):
        tmp = Path(tempfile.mkdtemp(prefix="sb_test_par_chunk_"))
        try:
            transcript = [
                {"start": 0, "end": 5, "timestamp": "00:00", "text": "a"},
                {"start": 590, "end": 600, "timestamp": "09:50", "text": "b"},
                {"start": 1180, "end": 1200, "timestamp": "19:40", "text": "c"},
            ]
            frames = [
                {"file": "f0.jpg", "seconds": 0.0, "timestamp": "00:00", "phash_diff_from_prev": 64},
                {"file": "f1.jpg", "seconds": 590.0, "timestamp": "09:50", "phash_diff_from_prev": 64},
                {"file": "f2.jpg", "seconds": 1180.0, "timestamp": "19:40", "phash_diff_from_prev": 64},
            ]
            active = 0
            peak = 0
            lock = threading.Lock()

            def fake_invoke(prompt, run_dir, workdir, model, attach, **kwargs):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.08)
                with lock:
                    active -= 1
                payload = json.loads(prompt.split("INPUT DATA:\n", 1)[1])
                start = payload.get("time_window", {}).get("start_sec", 0)
                return json.dumps({
                    "video_title": "T",
                    "overall_summary": "S",
                    "moments": [{
                        "timestamp": "00:00", "seconds": start, "category": "Concept",
                        "title": f"Win {start}", "speech_summary": "S", "frame_file": None,
                    }],
                    "trajectory": {},
                })

            with mock.patch.object(video, "invoke_opencode", fake_invoke):
                sb, _tr = video.run_chunked(
                    stem="long", video_name="long.mp4", frames_dir=tmp / "frames",
                    v_dir=tmp / "video", excluded_files=[], transcript=transcript, frames=frames,
                    valid_frames={f["file"] for f in frames}, base_instructions="BASE",
                    chunk_sec=600.0, overlap_sec=20.0, model=None, attach=None,
                    max_retries=0, max_workers=2,
                )
            self.assertEqual(len(sb["moments"]), 3)
            self.assertEqual([m["seconds"] for m in sb["moments"]], [0.0, 580.0, 1160.0])
            self.assertEqual(peak, 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_bundle_pass1_parallel_bounded(self):
        tmp = Path(tempfile.mkdtemp(prefix="sb_test_par_bundle_"))
        try:
            bundle_dir = tmp / "bundle"
            for idx in range(3):
                _make_image(bundle_dir / f"{idx}.png", idx)
            active = 0
            peak = 0
            lock = threading.Lock()

            def fake_analyze(record, *args, **kwargs):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.08)
                with lock:
                    active -= 1
                return {
                    "note_title": "N",
                    "items": [schema.normalize_item({
                        "kind": "image_note", "source": record["source"],
                        "category": "Concept", "title": f"T {record['source']}", "summary": "S",
                    })],
                    "trajectory": {},
                    "cache_hit": False,
                }

            def fake_pass2(prompt, run_dir, workdir, model, attach, **kwargs):
                payload = json.loads(prompt.split("INPUT DATA:\n", 1)[1])
                refs = payload["sources"]
                return json.dumps({
                    "title": "Guide", "overall_summary": "All", "tags": ["topic"],
                    "items": [{
                        "category": "Concept", "title": "Merged", "summary": "Merged summary",
                        "source_refs": refs, "tags": ["topic"],
                    }],
                    "trajectory": {},
                })

            with mock.patch.object(bundle, "analyze_image", fake_analyze), \
                    mock.patch.object(bundle, "invoke_opencode", fake_pass2):
                result = bundle.run_bundle_job(
                    bundle_dir, bundle_name="b", work_root=tmp / "work", output_root=tmp / "out",
                    image_instructions="I", bundle_instructions="B", max_retries=0,
                    max_workers=2, quiet=True,
                )
            self.assertEqual(result["items"], 1)
            self.assertEqual(peak, 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class WorkspaceAndStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_phase3_ws_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_work_dirs_are_namespaced_by_kind(self):
        work = self.tmp / "work"
        self.assertEqual(workspace.video_work_dir(work, "same"), work / "videos" / "same")
        self.assertEqual(workspace.image_work_dir(work, "same"), work / "images" / "same")
        self.assertEqual(workspace.bundle_work_dir(work, "same"), work / "bundles" / "same")
        # Legacy flat cache dirs are still reused when they contain artifacts.
        legacy = work / "same"
        legacy.mkdir(parents=True)
        (legacy / "transcript.json").write_text("[]", encoding="utf-8")
        self.assertEqual(workspace.video_work_dir(work, "same"), legacy)
        self.assertEqual(workspace.image_work_dir(work, "same"), work / "images" / "same")
        self.assertEqual(workspace.inbox_logs_dir(work, "image", "slug"), work / "_logs" / "image" / "slug")

    def test_fresh_video_uses_videos_namespace(self):
        work = self.tmp / "work"
        output = self.tmp / "output"
        stem = "fresh"
        v_dir = work / "videos" / stem
        frames_dir = v_dir / "frames"
        frames_dir.mkdir(parents=True)
        (v_dir / "transcript.json").write_text(json.dumps([{"start": 0, "end": 2, "timestamp": "00:00", "text": "hi"}]), encoding="utf-8")
        (v_dir / "candidate_frames.json").write_text(json.dumps([{"file": "frame_0000_0000s.jpg", "seconds": 0.0, "timestamp": "00:00", "phash_diff_from_prev": 64}]), encoding="utf-8")
        valid = json.dumps({
            "video_title": "T", "overall_summary": "S",
            "moments": [{"timestamp": "00:00", "seconds": 0, "category": "Concept", "title": "A", "speech_summary": "S", "frame_file": None}],
            "trajectory": {},
        })
        with mock.patch.object(video, "invoke_opencode", lambda *a, **k: valid):
            result = video.process_video(
                video_path=Path("fresh.mp4"), excluded_files=[], work_root=work, output_root=output,
                base_instructions="BASE", whisper_model="base", device="cpu", sample_fps=1.0,
                hash_threshold=5, max_width=1280, model=None, attach=None, skip_prep=True,
                max_retries=0, quiet=True,
            )
        self.assertTrue((work / "videos" / stem / "storyboard.json").exists())
        self.assertFalse((work / stem).exists())
        self.assertTrue(Path(result["html_path"]).exists())

    def test_output_namer_survives_project_move_and_uses_relative_root(self):
        project = self.tmp / "project"
        work = project / "work"
        output = project / "output"
        output.mkdir(parents=True)
        namer = naming.OutputNamer(work, output)
        filename = namer.allocate(source_key="image:abc123", title="Note", fallback_stem="n")
        (output / filename).write_text("body\n", encoding="utf-8")
        namer.commit(source_key="image:abc123", filename=filename, title="Note", kind="image_note", markdown="body\n")
        index = json.loads((work / "_outputs.json").read_text(encoding="utf-8"))
        self.assertEqual(index["entries"]["image:abc123"]["output_root"], "../output")

        moved = self.tmp / "moved"
        project.rename(moved)
        namer2 = naming.OutputNamer(moved / "work", moved / "output")
        self.assertEqual(namer2.allocate(source_key="image:abc123", title="Note", fallback_stem="n"), filename)

    def test_inbox_state_keys_are_content_hashes_and_rename_skips(self):
        root = self.tmp / "hub"
        request = inbox.InboxRequest(
            root=root, inbox_dir=Path("inbox"), processed_dir=Path("processed"),
            domains_dir=Path("domains"), shared_dir=Path("shared"), work_dir=Path("work"),
            state_file=Path("state.json"), archive=False, quiet=True,
        )
        inbox.init_hub(request)
        inbox_dir = root / "inbox" / "backend-development"
        _make_image(inbox_dir / "one.png", 0)
        calls = []

        def fake_extract(item, req, item_root, emit, cancel_event):
            calls.append(item["key"])
            return {"kind": "image", "title": "Note", "items": [{"title": "Note", "summary": "S"}]}

        with mock.patch.object(inbox, "_extract_item", fake_extract):
            first = inbox.process_inbox(request)
        self.assertEqual(first["processed"], 1)
        digest = inbox.item_sha256(inbox_dir / "one.png")
        state = inbox.load_state(root / "state.json")
        key = inbox.state_item_key("image", digest)
        self.assertIn(key, state["items"])

        # Same bytes under a new name: content-hash record is reused, not re-extracted.
        (inbox_dir / "one.png").rename(inbox_dir / "renamed.png")
        with mock.patch.object(inbox, "_extract_item", fake_extract):
            second = inbox.process_inbox(request)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(second["processed"], 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(inbox.load_state(root / "state.json")["items"][key]["source_path"], "backend-development/one.png")

    def test_inbox_lock_rejects_concurrent_and_cleans_up(self):
        root = self.tmp / "hub-lock"
        request = inbox.InboxRequest(
            root=root, inbox_dir=Path("inbox"), processed_dir=Path("processed"),
            domains_dir=Path("domains"), shared_dir=Path("shared"), work_dir=Path("work"),
            state_file=Path("state.json"), quiet=True,
        )
        inbox.init_hub(request)
        lock = root / "work" / "_inbox.lock"
        lock.write_text("other-run\n", encoding="utf-8")
        with self.assertRaises(errors.FatalError):
            inbox.process_inbox(request)
        self.assertTrue(lock.exists())
        lock.unlink()
        summary = inbox.process_inbox(request)
        self.assertEqual(summary["processed"], 0)
        self.assertFalse(lock.exists())


class StoryboardMarkdownTests(unittest.TestCase):
    def _storyboard(self) -> dict:
        return {
            "video_title": "Demo Video",
            "overall_summary": "Overall overview that is not rendered in HTML.",
            "moments": [
                {
                    "timestamp": "00:40–01:02",
                    "seconds": 40.0,
                    "category": "Pitfall",
                    "title": "Product sprawl versus single-product focus",
                    "speech_summary": "Selling dozens of products dilutes focus.",
                    "sub_points": ["Spreading effort dilutes focus", "Concentrate on one offer"],
                    "frame_file": "frame_0044_0060s.jpg",
                },
                {
                    "timestamp": "01:57–02:19",
                    "seconds": 117.0,
                    "category": "Definition",
                    "title": "Ebooks solve one problem",
                    "speech_summary": "Short PDFs solve one problem.",
                    "sub_points": [],
                    "frame_file": None,
                },
            ],
        }

    def test_storyboard_markdown_mirrors_html_text_without_images(self):
        md = render_storyboard_markdown(self._storyboard(), output_language="en")
        self.assertTrue(md.startswith("# Demo Video\n"))
        self.assertIn("## Product sprawl versus single-product focus", md)
        self.assertIn("*Pitfall · 00:40–01:02 · #1 / 2*", md)
        self.assertIn("Selling dozens of products dilutes focus.", md)
        self.assertIn("- Spreading effort dilutes focus", md)
        self.assertIn("- Concentrate on one offer", md)
        self.assertIn("## Ebooks solve one problem", md)
        self.assertIn("*Definition · 01:57–02:19 · #2 / 2*", md)
        self.assertNotIn("frame_", md)
        self.assertNotIn("![]", md)
        self.assertNotIn("Overall overview", md)

    def test_storyboard_markdown_localizes_categories(self):
        md = render_storyboard_markdown(self._storyboard(), output_language="es")
        self.assertIn("*Error común · 00:40–01:02 · #1 / 2*", md)
        self.assertIn("*Definición · 01:57–02:19 · #2 / 2*", md)

    def test_wiki_storyboard_note_is_single_and_publishes_one_stub(self):
        tmp = Path(tempfile.mkdtemp(prefix="sb_test_storyboard_note_"))
        try:
            hub = tmp / "hub"
            kb = tmp / "kb"
            (kb / "markdown" / "03-Resources" / "auto").mkdir(parents=True)
            (kb / "library" / "generated" / "video-summaries").mkdir(parents=True)
            store = WikiStore(hub / "domains")
            storyboard = self._storyboard()
            body = render_storyboard_markdown(storyboard)
            note = store.upsert_storyboard_note(
                "backend-development",
                title="Demo Video",
                body=body,
                summary="Overview.",
                sources=["videos/demo.mp4"],
                storyboards=["demo.html"],
                updated_at="2026-12-31T10:00:00",
            )
            self.assertEqual(note["kind"], "storyboard_note")
            self.assertEqual(note["action"], "created")
            storyboards_dir = hub / "domains" / "backend-development" / "storyboards"
            storyboards_dir.mkdir(parents=True, exist_ok=True)
            (storyboards_dir / "demo.html").write_text("<html><body>demo</body></html>", encoding="utf-8")

            summary = kb_publish.publish_kb(
                kb_publish.KbPublishRequest(root=hub, kb_root=kb),
                now=__import__("datetime").datetime(2026, 12, 31),
            )
            self.assertEqual(summary["notes_created"], 1)
            auto_dir = kb / "markdown" / "03-Resources" / "auto"
            stubs = sorted(auto_dir.glob("*.md"))
            self.assertEqual([p.name for p in stubs], ["demo-video.md"])
            text = stubs[0].read_text(encoding="utf-8")
            self.assertIn("type: resource", text)
            self.assertIn("source: eval-storyboard", text)
            self.assertIn("# Demo Video", text)
            self.assertIn("## Product sprawl versus single-product focus", text)
            self.assertIn("*Pitfall · 00:40–01:02 · #1 / 2*", text)
            self.assertIn("Selling dozens of products dilutes focus.", text)
            self.assertIn("- Spreading effort dilutes focus", text)
            self.assertNotIn("../storyboards/", text)
            self.assertNotIn("frame_", text)
            self.assertIn("- html: library/generated/video-summaries/demo.html", text)
            self.assertIn("- source: videos/demo.mp4", text)

            # Updating the same video keeps one hub note and one KB stub.
            updated = store.upsert_storyboard_note(
                "backend-development",
                title="Demo Video",
                body=render_storyboard_markdown({**storyboard, "moments": storyboard["moments"][:1]}),
                summary="Overview v2.",
                sources=["videos/demo.mp4"],
                storyboards=["demo.html"],
                updated_at="2026-12-31T11:00:00",
            )
            self.assertEqual(updated["action"], "updated")
            self.assertEqual(len(list((hub / "domains" / "backend-development" / "wiki").glob("*.md"))), 1)
            summary2 = kb_publish.publish_kb(
                kb_publish.KbPublishRequest(root=hub, kb_root=kb),
                now=__import__("datetime").datetime(2026, 12, 31),
            )
            self.assertEqual(summary2["notes_updated"], 1)
            self.assertEqual([p.name for p in sorted(auto_dir.glob("*.md"))], ["demo-video.md"])
            self.assertNotIn("## Ebooks solve one problem", stubs[0].read_text(encoding="utf-8"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_phase3_perf_"))
        self.domains = self.tmp / "domains"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_rebuild_links_parses_notes_once_per_pass(self):
        store = WikiStore(self.domains)
        for idx in range(6):
            store.upsert_note("backend-development", title=f"FastAPI Note {idx}", summary="S", tags=["fastapi"])
        with mock.patch("pipeline.wiki.parse_wiki_note", wraps=__import__("pipeline.wiki", fromlist=["parse_wiki_note"]).parse_wiki_note) as parser:
            first = store.rebuild_links("backend-development")
            calls_first = parser.call_count
            second = store.rebuild_links("backend-development")
            calls_second = parser.call_count - calls_first
        self.assertGreater(first["links"], 0)
        self.assertEqual(second["updated"], 0)
        self.assertEqual(calls_first, 6)
        self.assertEqual(calls_second, 6)

    def test_sync_memory_loads_once_per_sync(self):
        notes = []
        for idx, tag in enumerate(("baseline", "experiment", "ruled-out", "baseline")):
            notes.append({
                "title": f"Note {idx}", "summary": f"S {idx}",
                "tags": [tag], "sources": [f"src{idx}"],
            })
        real_load = context.load_memory
        calls = []

        def counting_load(*args, **kwargs):
            calls.append(1)
            return real_load(*args, **kwargs)

        with mock.patch.object(context, "load_memory", side_effect=counting_load):
            result = context.sync_memory_from_wiki(self.domains, "backend-development", wiki_notes=notes)
        self.assertEqual(result["added"], 4)
        self.assertLessEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
