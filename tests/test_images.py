import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

import build_storyboard as bs
import pipeline.images as images
from pipeline.events import Reporter
from pipeline.render_md import render_image_markdown, render_note_trajectory_md
from pipeline.schema import NORMALIZED_ITEM_FIELDS


def make_image(path: Path, color=(80, 160, 90), size=(320, 200), variant: int = 0, exif_datetime: str | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, (245, 245, 245) if variant == 0 else color)
    draw = ImageDraw.Draw(im)
    if variant == 0:
        draw.rectangle((30, 40, 140, 120), fill=(98, 210, 111), outline=(0, 0, 0), width=3)
        draw.rectangle((180, 60, 290, 160), fill=(232, 131, 77), outline=(0, 0, 0), width=3)
    elif variant == 1:
        draw.ellipse((40, 30, 250, 170), fill=(78, 190, 200), outline=(0, 0, 0), width=4)
        draw.line((0, 0, 320, 200), fill=(232, 131, 77), width=5)
    else:
        for i in range(0, 320, 20):
            draw.rectangle((i, 0, i + 10, 200), fill=(i % 255, 40, 200 - i % 180))
    kwargs = {}
    if exif_datetime:
        exif = Image.Exif()
        exif[36867] = exif_datetime
        exif[306] = exif_datetime
        kwargs["exif"] = exif
    if path.suffix.lower() in (".jpg", ".jpeg"):
        im.save(path, quality=92, **kwargs)
    else:
        im.save(path, **kwargs)


def image_response(note_title="Setup guide", items=None, key_decisions=None):
    if items is None:
        items = [{
            "category": "Instructions",
            "title": "Configure the environment",
            "summary": "Install dependencies before running the tool.",
            "sub_points": ["Create a virtual environment", "Pin dependencies"],
            "tags": ["setup", "python"],
            "selection_rationale": "Actionable setup steps.",
        }]
    return json.dumps({
        "note_title": note_title,
        "items": items,
        "trajectory": {"key_decisions": key_decisions or ["one item is sufficient"], "uncertainties": []},
    })


class ImageHelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_images_"))
        self.root = self.tmp / "inputs"
        self.root.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_list_images_and_records(self):
        make_image(self.root / "b.png")
        make_image(self.root / "a.jpg", variant=1)
        (self.root / "notes.txt").write_text("x", encoding="utf-8")
        make_image(self.root / "sub" / "c.webp", variant=2)
        self.assertEqual([p.name for p in images.list_images(self.root)], ["a.jpg", "b.png"])
        self.assertEqual([p.name for p in images.list_images(self.root, recursive=True)], ["a.jpg", "b.png", "c.webp"])
        self.assertEqual(images.list_images(self.tmp / "missing"), [])

        record = images.make_image_record(self.root / "a.jpg", self.root)
        self.assertEqual(record["source"], "a.jpg")
        self.assertEqual(record["width"], 320)
        self.assertEqual(record["height"], 200)
        self.assertEqual(len(record["file_sha256"]), 64)
        self.assertTrue(record["captured_at"])
        self.assertEqual(record["phash"], str(images.imagehash.phash(Image.open(self.root / "a.jpg").convert("RGB"))))
        nested = images.make_image_record(self.root / "sub" / "c.webp", self.root)
        self.assertEqual(nested["source"], "sub/c.webp")

    def test_captured_at_exif_and_mtime_fallback(self):
        exif_path = self.root / "exif.jpg"
        make_image(exif_path, exif_datetime="2025:03:04 05:06:07")
        self.assertEqual(images.captured_at_for_image(exif_path), "2025-03-04T05:06:07")

        plain = self.root / "plain.png"
        make_image(plain)
        ts = 1700000000
        os.utime(plain, (ts, ts))
        self.assertEqual(
            images.captured_at_for_image(plain),
            datetime.fromtimestamp(ts).isoformat(timespec="seconds"),
        )
        self.assertIsNone(images._parse_exif_datetime("garbage"))
        self.assertIsNone(images._parse_exif_datetime(None))
        self.assertEqual(images._parse_exif_datetime("2025-01-02 03:04:05"), "2025-01-02T03:04:05")

    def test_prepare_image_copy_downscales_and_preserves_original(self):
        source = self.root / "big.png"
        make_image(source, size=(2000, 1000))
        before = source.read_bytes()
        dest = self.tmp / "work" / "image.jpg"
        info = images.prepare_image_copy(source, dest, max_width=800)
        self.assertEqual(info["width"], 800)
        self.assertEqual(info["height"], 400)
        self.assertEqual(info["original_width"], 2000)
        self.assertEqual(source.read_bytes(), before)
        with Image.open(dest) as im:
            self.assertEqual(im.size, (800, 400))
            self.assertEqual(im.format, "JPEG")

    def test_dedupe_image_records(self):
        make_image(self.root / "one.png", variant=0)
        make_image(self.root / "one_copy.png", variant=0)
        make_image(self.root / "one_near.png", variant=0, size=(322, 200))
        make_image(self.root / "different.png", variant=2)
        records = [images.make_image_record(p, self.root) for p in images.list_images(self.root)]
        kept, duplicates = images.dedupe_image_records(records, 5)
        self.assertEqual([r["source"] for r in kept], ["different.png", "one.png"])
        self.assertEqual([d["source"] for d in duplicates], ["one_copy.png", "one_near.png"])
        self.assertEqual(duplicates[0]["duplicate_of"], "one.png")
        self.assertEqual(duplicates[0]["phash_distance"], 0)
        self.assertIn("phash_distance", duplicates[1])
        kept_zero, dup_zero = images.dedupe_image_records(records, 0)
        self.assertEqual(len(kept_zero), 4)
        self.assertEqual(dup_zero, [])

    def test_validate_image_response(self):
        parsed = json.loads(image_response(items=[
            {
                "category": "instructions",
                "title": "First item",
                "summary": "Do the first thing.",
                "sub_points": ["a", "b"],
                "tags": ["t1"],
                "selection_rationale": "r",
            },
            {
                "category": "Concept",
                "title": "Second item",
                "summary": "Understand the idea.",
                "sub_points": [],
                "tags": ["t2", "t1"],
                "selection_rationale": "r2",
            },
        ]))
        result = images.validate_image_response(parsed, source="shots/one.png", captured_at="2025-01-01T00:00:00", output_language="es")
        self.assertEqual(result["note_title"], "Setup guide")
        self.assertEqual(len(result["items"]), 2)
        first = result["items"][0]
        self.assertEqual(tuple(first.keys()), NORMALIZED_ITEM_FIELDS)
        self.assertEqual(first["kind"], "image_note")
        self.assertEqual(first["source"], "shots/one.png")
        self.assertEqual(first["category"], "Instructions")
        self.assertEqual(first["asset"], "shots/one.png")
        self.assertEqual(first["captured_at"], "2025-01-01T00:00:00")
        self.assertEqual(first["language"], "es")
        self.assertEqual(first["tags"], ["t1"])
        self.assertEqual(result["items"][1]["category"], "Concept")
        self.assertEqual(result["trajectory"]["key_decisions"], ["one item is sufficient"])
        self.assertEqual(result["trajectory"]["sources_used"], ["image (shots/one.png)"])

        # Single-item fallback without `items` wrapper.
        single = images.validate_image_response(
            {"category": "Pitfall", "title": "Trap", "summary": "Avoid it."},
            source="x.png", captured_at="c",
        )
        self.assertEqual(len(single["items"]), 1)
        self.assertEqual(single["items"][0]["category"], "Pitfall")

        # Empty items allowed; missing items key rejected; bad item rejected.
        self.assertEqual(images.validate_image_response({"items": []}, source="x.png", captured_at="c")["items"], [])
        with self.assertRaises(ValueError):
            images.validate_image_response({}, source="x.png", captured_at="c")
        with self.assertRaises(ValueError):
            images.validate_image_response({"items": [{"title": "", "summary": "x"}]}, source="x.png", captured_at="c")


class MarkdownRenderTests(unittest.TestCase):
    def _item(self, category="Instructions", title="Title", summary="Summary.", sub_points=None, tags=None):
        return {
            "category": category,
            "title": title,
            "summary": summary,
            "sub_points": sub_points or [],
            "tags": tags or [],
            "selection_rationale": "r",
        }

    def test_single_item_markdown(self):
        item = self._item(title="Configure <env>", summary='Install "deps".', sub_points=["Step one", "Step two"], tags=["setup", "python"])
        md = render_image_markdown("My Note", source='shots/setup "1".png', captured_at="2025-03-04T05:06:07", items=[item])
        self.assertTrue(md.startswith("---\n"))
        self.assertIn('source: "shots/setup \\"1\\".png"', md)
        self.assertIn('captured_at: "2025-03-04T05:06:07"', md)
        self.assertIn('category: "Instructions"', md)
        self.assertNotIn("categories:", md)
        self.assertIn('tags: ["setup", "python"]', md)
        self.assertIn('kind: "image_note"', md)
        self.assertIn("schema_version: 1", md)
        body = md.split("---\n\n", 1)[1]
        self.assertTrue(body.startswith("# My Note\n"))
        self.assertNotIn("\n## ", body)
        self.assertIn("Install \"deps\".", body)
        self.assertIn("- Step one", body)
        self.assertIn("- Step two", body)

    def test_multi_item_markdown_categories_tags_and_fallback_title(self):
        items = [
            self._item(category="Instructions", title="First", summary="Do this.", sub_points=["a"], tags=["x", "y"]),
            self._item(category="Concept", title="Second", summary="Know this.", sub_points=["b"], tags=["y", "z"]),
        ]
        md = render_image_markdown("", source="folder/image.png", captured_at="c", items=items)
        self.assertIn('category: "Instructions"', md)
        self.assertIn('categories: ["Instructions", "Concept"]', md)
        self.assertIn('tags: ["x", "y", "z"]', md)
        self.assertIn("# First", md)  # fallback title from first item
        self.assertIn("\n## First\n", md)
        self.assertIn("\n## Second\n", md)
        self.assertIn("Know this.", md)

    def test_empty_items_and_trajectory_markdown(self):
        md = render_image_markdown("", source="folder/image.png", captured_at="c", items=[])
        self.assertIn("# image", md)
        self.assertIn('category: "Concept"', md)
        traj_md = render_note_trajectory_md("Note", {
            "sources_used": ["image (a.png)"],
            "key_decisions": ["kept one item"],
            "uncertainties": ["blurry"],
            "item_rationales": [{"title": "T", "category": "Concept", "rationale": "why"}],
        })
        self.assertIn("# Trajectory Log — Note", traj_md)
        self.assertIn("- image (a.png)", traj_md)
        self.assertIn("- kept one item", traj_md)
        self.assertIn("- blurry", traj_md)
        self.assertIn("**T**: why", traj_md)


class AnalyzeImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_analyze_"))
        self.root = self.tmp / "inputs"
        self.root.mkdir()
        make_image(self.root / "shot.png", variant=1)
        self.record = images.make_image_record(self.root / "shot.png", self.root)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _analyze(self, **overrides):
        base_instructions = str(overrides.pop("base_instructions", "SCREENSHOT RULES"))
        params = dict(
            output_language="en",
            model=None,
            attach=None,
            max_width=1280,
            max_retries=2,
            force_rechunk=False,
        )
        params.update(overrides)
        return images.analyze_image(
            self.record,
            self.tmp / "work" / "shot" / "items" / "shot-slug",
            base_instructions,
            **params,
        )

    def test_analyze_image_extracts_normalized_items_and_caches(self):
        calls = []
        response = image_response(items=[
            {"category": "Instructions", "title": "Install deps", "summary": "Run pip install.", "sub_points": ["Use venv"], "tags": ["setup"], "selection_rationale": "r"},
            {"category": "Pitfall", "title": "Missing env var", "summary": "Auth fails when the key is unset.", "sub_points": [], "tags": ["auth"], "selection_rationale": "r2"},
        ])

        def fake_invoke(prompt, run_dir, workdir, model, attach, **kwargs):
            calls.append(prompt)
            return response

        with mock.patch.object(images, "invoke_opencode", fake_invoke):
            result = self._analyze(output_language="es")
        self.assertEqual(len(calls), 1)
        self.assertIn("SCREENSHOT RULES", calls[0])
        self.assertIn("OUTPUT LANGUAGE (Spanish / Español)", calls[0])
        self.assertIn("image_file", calls[0])
        self.assertIn("shot.png", calls[0])
        self.assertFalse(result["cache_hit"])
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["items"][0]["kind"], "image_note")
        self.assertEqual(result["items"][0]["language"], "es")
        self.assertEqual(result["items"][1]["category"], "Pitfall")
        item_dir = self.tmp / "work" / "shot" / "items" / "shot-slug"
        for name in ("image.jpg", "result.json", "meta.json", "raw_attempt_0.txt"):
            self.assertTrue((item_dir / name).exists(), name)
        meta = json.loads((item_dir / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["output_language"], "es")
        self.assertEqual(meta["image_sha256"], self.record["file_sha256"])
        self.assertEqual(meta["cache_version"], images.IMAGE_CACHE_VERSION)

        # Matching cache is reused without calling OpenCode.
        with mock.patch.object(images, "invoke_opencode", lambda *a, **k: self.fail("should not call")):
            cached = self._analyze(output_language="es")
        self.assertTrue(cached["cache_hit"])
        self.assertEqual(cached["items"], result["items"])

        # Prompt change invalidates cache.
        buf = io.StringIO()
        with mock.patch.object(images, "invoke_opencode", fake_invoke):
            with redirect_stdout(buf):
                self._analyze(output_language="es", base_instructions="SCREENSHOT RULES v2")
        self.assertEqual(len(calls), 2)
        self.assertIn("Cache stale", buf.getvalue())

        # Language, model and max_width changes invalidate cache.
        with mock.patch.object(images, "invoke_opencode", fake_invoke):
            self._analyze(output_language="en", base_instructions="SCREENSHOT RULES v2")
            self._analyze(output_language="en", base_instructions="SCREENSHOT RULES v2", model="other/model")
            self._analyze(output_language="en", base_instructions="SCREENSHOT RULES v2", model="other/model", max_width=640)
        self.assertEqual(len(calls), 5)

        # Changed image bytes invalidate cache.
        changed = dict(self.record)
        changed["file_sha256"] = "0" * 64
        with mock.patch.object(images, "invoke_opencode", fake_invoke):
            images.analyze_image(changed, self.tmp / "work" / "shot" / "items" / "shot-slug", "SCREENSHOT RULES", output_language="en", max_width=1280)
        self.assertEqual(len(calls), 6)

        # --force-rechunk ignores a matching cache.
        buf = io.StringIO()
        with mock.patch.object(images, "invoke_opencode", fake_invoke):
            with redirect_stdout(buf):
                self._analyze(output_language="en", base_instructions="SCREENSHOT RULES", max_width=1280, force_rechunk=True)
        self.assertEqual(len(calls), 7)
        self.assertIn("--force-rechunk: ignoring cached extraction", buf.getvalue())

    def test_analyze_image_retries_and_fails_cleanly(self):
        calls = []

        def flaky(prompt, run_dir, workdir, model, attach, **kwargs):
            calls.append(prompt)
            if len(calls) == 1:
                return "not json"
            return image_response()

        with mock.patch.object(images, "invoke_opencode", flaky):
            result = self._analyze(max_retries=1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(result["items"]), 1)
        self.assertIn("PREVIOUS ATTEMPT ERROR", calls[1])
        item_dir = self.tmp / "work" / "shot" / "items" / "shot-slug"
        self.assertTrue((item_dir / "raw_attempt_0.txt").exists())
        self.assertTrue((item_dir / "raw_attempt_1.txt").exists())

        fresh = self.tmp / "work" / "fail" / "items" / "x"
        with mock.patch.object(images, "invoke_opencode", lambda *a, **k: "bad json"):
            with self.assertRaises(RuntimeError):
                images.analyze_image(self.record, fresh, "RULES", max_retries=1)

    def test_analyze_image_corrupt_cache_regenerates(self):
        with mock.patch.object(images, "invoke_opencode", lambda *a, **k: image_response()):
            self._analyze()
        item_dir = self.tmp / "work" / "shot" / "items" / "shot-slug"
        (item_dir / "result.json").write_text("{broken", encoding="utf-8")
        calls = []
        buf = io.StringIO()
        with mock.patch.object(images, "invoke_opencode", lambda *a, **k: (calls.append(1), image_response())[1]):
            with redirect_stdout(buf):
                result = self._analyze()
        self.assertEqual(len(calls), 1)
        self.assertIn("invalid", buf.getvalue())
        self.assertEqual(len(result["items"]), 1)


class ProcessImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_process_img_"))
        self.inputs = self.tmp / "inputs"
        self.inputs.mkdir()
        make_image(self.inputs / "one.png", variant=0)
        make_image(self.inputs / "one_dup.png", variant=0)
        make_image(self.inputs / "two.png", variant=2)
        self.work = self.tmp / "work"
        self.output = self.tmp / "output"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_process_image_file_generates_markdown_work_and_events(self):
        record = images.make_image_record(self.inputs / "two.png", self.inputs)
        events = []
        with mock.patch.object(images, "invoke_opencode", lambda *a, **k: image_response(
            note_title="Caching overview",
            items=[{"category": "Concept", "title": "Cache hits", "summary": "Serve repeated reads from memory.", "sub_points": ["Lower latency"], "tags": ["caching"], "selection_rationale": "r"}],
        )):
            result = images.process_image_file(
                record,
                work_root=self.work,
                output_root=self.output,
                base_instructions="RULES",
                output_language="en",
                emit=events.append,
            )
        self.assertEqual(result["kind"], "image_note")
        self.assertEqual(result["stem"], "two")
        self.assertEqual(result["items"], 1)
        md_path = self.output / "caching-overview.md"
        self.assertEqual(result["md_path"], str(md_path))
        self.assertEqual(result["output_name"], "caching-overview.md")
        self.assertEqual(result["title_slug"], "caching-overview")
        md = md_path.read_text(encoding="utf-8")
        self.assertIn('source: "two.png"', md)
        self.assertIn("# Caching overview", md)
        self.assertIn("Serve repeated reads from memory.", md)
        work_dir = self.work / "images" / "two"
        self.assertTrue((work_dir / "items.json").exists())
        self.assertTrue((work_dir / "trajectory.json").exists())
        self.assertTrue((work_dir / "trajectory.md").exists())
        traj = json.loads((work_dir / "trajectory.json").read_text(encoding="utf-8"))
        self.assertEqual(traj["kind"], "image_note")
        self.assertEqual(traj["pipeline_version"], bs.PIPELINE_VERSION)
        self.assertEqual(traj["output_language"], "en")
        self.assertEqual(traj["filename_mode"], "content")
        self.assertEqual(traj["output_file"], "caching-overview.md")
        self.assertEqual(traj["output_slug"], "caching-overview")
        self.assertIn("prompt_sha256", traj)
        self.assertEqual(traj["item_rationales"][0]["title"], "Cache hits")
        names = [event["event"] for event in events]
        for expected in ("run_started", "image_prepare_started", "image_extraction_attempt", "image_extraction_completed", "artifacts_written", "run_completed"):
            self.assertIn(expected, names)
        self.assertEqual(events[0]["kind"], "image_note")
        self.assertEqual(names[-1], "run_completed")
        self.assertEqual(events[-1]["md_path"], str(md_path))

    def test_process_image_file_cancel_and_jsonl(self):
        record = images.make_image_record(self.inputs / "two.png", self.inputs)
        cancel = threading.Event()
        cancel.set()
        events = []
        with mock.patch.object(images, "invoke_opencode", lambda *a, **k: self.fail("should not call")):
            with self.assertRaises(bs.PipelineCancelled):
                images.process_image_file(record, work_root=self.work, output_root=self.output, base_instructions="R", cancel_event=cancel, emit=events.append)
        self.assertEqual(events[-1]["event"], "run_cancelled")

        record2 = images.make_image_record(self.inputs / "one.png", self.inputs)
        buf = io.StringIO()
        with mock.patch.object(images, "invoke_opencode", lambda *a, **k: image_response()):
            with redirect_stdout(buf):
                images.process_image_file(record2, work_root=self.work, output_root=self.output, base_instructions="R", events_jsonl=True)
        lines = [json.loads(line) for line in buf.getvalue().splitlines()]
        self.assertEqual(lines[0]["event"], "run_started")
        self.assertEqual(lines[-1]["event"], "run_completed")

    def test_run_image_inputs_dedupes_loose_images(self):
        paths = images.list_images(self.inputs)
        self.assertEqual(len(paths), 3)
        events = []
        calls = []

        def fake_invoke(prompt, run_dir, workdir, model, attach, **kwargs):
            calls.append(prompt)
            return image_response()

        with mock.patch.object(images, "invoke_opencode", fake_invoke):
            results = images.run_image_inputs(
                paths,
                source_root=self.inputs,
                work_root=self.work,
                output_root=self.output,
                base_instructions="RULES",
                max_width=1280,
                hash_threshold=5,
                max_retries=0,
                emit=events.append,
            )
        self.assertEqual(len(calls), 2)
        self.assertEqual(sorted(r["source"] for r in results), ["one.png", "two.png"])
        self.assertTrue((self.output / "setup-guide.md").exists())
        self.assertTrue((self.output / "setup-guide-2.md").exists())
        self.assertFalse((self.output / "one.md").exists())
        self.assertFalse((self.output / "one_dup.md").exists())
        self.assertFalse((self.output / "setup-guide-3.md").exists())
        self.assertEqual(
            {r["source"]: r["output_name"] for r in results},
            {"one.png": "setup-guide.md", "two.png": "setup-guide-2.md"},
        )
        index = json.loads((self.work / "_outputs.json").read_text(encoding="utf-8"))
        self.assertEqual(index["version"], 1)
        self.assertEqual(len(index["entries"]), 2)
        dup_events = [e for e in events if e["event"] == "image_duplicate_skipped"]
        self.assertEqual(len(dup_events), 1)
        self.assertEqual(dup_events[0]["source"], "one_dup.png")
        self.assertEqual(dup_events[0]["duplicate_of"], "one.png")
        dedupe_log = self.work / "_logs" / "images" / "image_dedupe.json"
        self.assertTrue(dedupe_log.exists())
        logged = json.loads(dedupe_log.read_text(encoding="utf-8"))
        self.assertEqual(logged["kept"], ["one.png", "two.png"])
        self.assertEqual(logged["duplicates"][0]["source"], "one_dup.png")

    def test_cli_image_mode(self):
        out_dir = self.tmp / "cli_output"
        work_dir = self.tmp / "cli_work"
        response = image_response()
        argv = [
            "build_storyboard.py",
            "--inputs-dir", str(self.inputs),
            "--input-type", "image",
            "--work-dir", str(work_dir),
            "--output-dir", str(out_dir),
            "--input-type", "image",
        ]
        with mock.patch.object(sys, "argv", argv):
            with mock.patch.object(images, "invoke_opencode", lambda *a, **k: response):
                bs.main()
        self.assertTrue((out_dir / "setup-guide.md").exists())
        self.assertTrue((out_dir / "setup-guide-2.md").exists())
        self.assertFalse((out_dir / "one.md").exists())
        self.assertFalse((out_dir / "one_dup.md").exists())
        self.assertTrue((work_dir / "images" / "one" / "trajectory.json").exists())
        traj = json.loads((work_dir / "images" / "one" / "trajectory.json").read_text(encoding="utf-8"))
        self.assertEqual(traj["output_file"], "setup-guide.md")

    def test_cli_source_filename_mode_and_slug_length(self):
        out_dir = self.tmp / "source_output"
        work_dir = self.tmp / "source_work"
        argv = [
            "build_storyboard.py",
            "--inputs-dir", str(self.inputs),
            "--input-type", "image",
            "--filename-mode", "source",
            "--work-dir", str(work_dir),
            "--output-dir", str(out_dir),
        ]
        with mock.patch.object(sys, "argv", argv):
            with mock.patch.object(images, "invoke_opencode", lambda *a, **k: image_response()):
                bs.main()
        self.assertTrue((out_dir / "one.md").exists())
        self.assertTrue((out_dir / "two.md").exists())
        self.assertFalse((out_dir / "setup-guide.md").exists())
        traj = json.loads((work_dir / "images" / "one" / "trajectory.json").read_text(encoding="utf-8"))
        self.assertEqual(traj["filename_mode"], "source")
        self.assertEqual(traj["output_file"], "one.md")

    def test_cli_missing_image_prompt(self):
        argv = [
            "build_storyboard.py",
            "--inputs-dir", str(self.inputs),
            "--input-type", "image",
            "--image-prompt-file", str(self.tmp / "missing.md"),
            "--work-dir", str(self.tmp / "w"),
            "--output-dir", str(self.tmp / "o"),
        ]
        with mock.patch.object(sys, "argv", argv):
            with redirect_stdout(io.StringIO()), redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    bs.main()
        self.assertEqual(ctx.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
