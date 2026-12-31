import io
import json
import shutil
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

import build_storyboard as bs
import pipeline.bundle as bundle
import pipeline.images as images
from pipeline.prompts import build_bundle_agent_prompt, build_image_agent_prompt
from pipeline.render_md import render_bundle_markdown
from pipeline.schema import ALLOWED_CATEGORIES


def make_image(path: Path, variant: int = 0, size=(320, 200)):
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, (245, 245, 245))
    draw = ImageDraw.Draw(im)
    if variant == 0:
        draw.rectangle((30, 40, 140, 120), fill=(98, 210, 111), outline=(0, 0, 0), width=3)
        draw.rectangle((180, 60, 290, 160), fill=(232, 131, 77), outline=(0, 0, 0), width=3)
    elif variant == 1:
        draw.ellipse((40, 30, 250, 170), fill=(78, 190, 200), outline=(0, 0, 0), width=4)
        draw.line((0, 0, 320, 200), fill=(232, 131, 77), width=5)
    elif variant == 2:
        for i in range(0, 320, 20):
            draw.rectangle((i, 0, i + 10, 200), fill=(i % 255, 40, 200 - i % 180))
    elif variant == 3:
        draw.rectangle((0, 0, 160, 100), fill=(200, 30, 120))
        draw.ellipse((160, 100, 320, 200), fill=(30, 200, 200))
    else:
        draw.polygon([(160, 20), (300, 180), (20, 180)], fill=(240, 180, 40))
        draw.rectangle((120, 120, 200, 190), fill=(20, 20, 20))
    im.save(path)


def bundle_response(title="Topic Guide", source_refs=None, items=None, key_decisions=None):
    if source_refs is None:
        source_refs = ["01.png", "02.png"]
    if items is None:
        items = [{
            "category": "Concept",
            "title": "Core concept",
            "summary": "The main takeaway across both sources.",
            "sub_points": ["Point one", "Point two"],
            "tags": ["topic", "core"],
            "source_refs": source_refs,
            "selection_rationale": "Both sources describe the same concept.",
        }]
    return json.dumps({
        "title": title,
        "overall_summary": "A concise overview of the topic.",
        "tags": ["topic", "guide"],
        "items": items,
        "trajectory": {"key_decisions": key_decisions or ["merged overlapping items"], "uncertainties": ["minor"]},
    })


def pass1_response(source: str):
    if "02" in source:
        items = [{
            "category": "Instructions",
            "title": "Run the setup",
            "summary": "Install and configure the tool.",
            "sub_points": ["Install deps", "Run setup"],
            "tags": ["setup"],
            "selection_rationale": "Actionable steps.",
        }]
    else:
        items = [{
            "category": "Concept",
            "title": "Core idea",
            "summary": "Understand the main concept.",
            "sub_points": ["Why it matters"],
            "tags": ["concept"],
            "selection_rationale": "Key concept.",
        }]
    title = f"{Path(source).stem} note"
    return json.dumps({
        "note_title": title,
        "items": items,
        "trajectory": {"key_decisions": [f"extracted from {source}"], "uncertainties": [f"u {source}"]},
    })


class FakeOpenCode:
    """Routes pass-1 image prompts and pass-2 bundle prompts."""

    def __init__(self, pass2_script=None, cancel_event=None, cancel_after_first=False):
        self.calls: list[str] = []
        self.pass2_script = list(pass2_script or [])
        self.cancel_event = cancel_event
        self.cancel_after_first = cancel_after_first
        self.pass2_calls = 0

    def __call__(self, prompt, run_dir, workdir, model, attach, **kwargs):
        self.calls.append(prompt)
        payload = json.loads(prompt.split("INPUT DATA:\n", 1)[1])
        if "image_file" in payload:
            if self.cancel_after_first and len(self.calls) == 1 and self.cancel_event is not None:
                self.cancel_event.set()
            return pass1_response(payload["source_name"])
        self.pass2_calls += 1
        if self.pass2_script:
            nxt = self.pass2_script.pop(0)
            return nxt if isinstance(nxt, str) else json.dumps(nxt)
        refs = payload["sources"][:2]
        bundle_name = payload.get("bundle_name", "topic")
        title = "Topic Guide" if bundle_name == "topic" else f"{bundle_name.replace('_', ' ').title()} Guide"
        return bundle_response(title=title, source_refs=refs)


class BundleValidationTests(unittest.TestCase):
    def test_validate_bundle_response_and_source_refs(self):
        parsed = json.loads(bundle_response(
            source_refs=["01.png", "nested/02.png"],
            items=[
                {
                    "category": "instructions",
                    "title": "Setup",
                    "summary": "Do setup.",
                    "sub_points": ["a", ""],
                    "tags": ["t1"],
                    "source_refs": ["01.png", "02.png"],  # basename resolves uniquely
                    "selection_rationale": "r",
                },
                {
                    "category": "Unknown",
                    "title": "Concept",
                    "summary": "Know this.",
                    "source_refs": "./nested/02.png",
                },
            ],
        ))
        result = bundle.validate_bundle_response(parsed, valid_sources=["01.png", "nested/02.png"])
        self.assertEqual(result["title"], "Topic Guide")
        self.assertEqual(result["overall_summary"], "A concise overview of the topic.")
        self.assertEqual(result["tags"], ["topic", "guide"])
        self.assertEqual(result["items"][0]["category"], "Instructions")
        self.assertEqual(result["items"][0]["sub_points"], ["a"])
        self.assertEqual(result["items"][0]["source_refs"], ["01.png", "nested/02.png"])
        self.assertEqual(result["items"][1]["category"], "Concept")
        self.assertEqual(result["items"][1]["source_refs"], ["nested/02.png"])
        self.assertEqual(result["items"][1]["sub_points"], [])
        self.assertEqual(result["trajectory"]["key_decisions"], ["merged overlapping items"])

        # String source_refs accepted.
        single_ref = bundle.validate_bundle_response(
            {"title": "T", "items": [{"title": "I", "summary": "S", "source_refs": "a.png"}]},
            valid_sources=["a.png"],
        )
        self.assertEqual(single_ref["items"][0]["source_refs"], ["a.png"])

        bad_cases = [
            ({"items": []}, "title"),
            ({"title": "T"}, "items"),
            ({"title": "T", "items": [{"title": "", "source_refs": ["a.png"]}]}, "title"),
            ({"title": "T", "items": [{"title": "I"}]}, "source_refs"),
            ({"title": "T", "items": [{"title": "I", "source_refs": ["nope.png"]}]}, "unknown source_ref"),
            ({"title": "T", "items": [{"title": "I", "source_refs": ["a.png", "bad.png"]}]}, "unknown source_ref"),
        ]
        for parsed_bad, text in bad_cases:
            with self.assertRaises(ValueError) as ctx:
                bundle.validate_bundle_response(parsed_bad, valid_sources=["a.png"])
            self.assertIn(text, str(ctx.exception))

    def test_bundle_fingerprint_changes_with_inputs(self):
        kwargs = dict(
            prompt_sha256="p",
            output_language="en",
            model=None,
            bundle_name="topic",
            items=[{"title": "A"}],
            sources=["a.png"],
        )
        base = bundle.bundle_fingerprint(**kwargs)
        self.assertEqual(base, bundle.bundle_fingerprint(**kwargs))
        for change in [
            {"prompt_sha256": "p2"},
            {"output_language": "es"},
            {"model": "m"},
            {"bundle_name": "other"},
            {"items": [{"title": "B"}]},
            {"sources": ["a.png", "b.png"]},
        ]:
            altered = dict(kwargs)
            altered.update(change)
            self.assertNotEqual(base, bundle.bundle_fingerprint(**altered), change)


class BundleRenderTests(unittest.TestCase):
    def _bundle(self):
        return {
            "title": "System Design Guide",
            "overall_summary": "A short overview.",
            "tags": ["system-design", "guide"],
            "items": [
                {
                    "category": "Pitfall",
                    "title": "Avoid unbounded queues",
                    "summary": "Queues hide overload.",
                    "sub_points": ["Monitor depth"],
                    "tags": ["queues"],
                    "source_refs": ["02.png"],
                },
                {
                    "category": "Concept",
                    "title": "Caching",
                    "summary": "Serve reads from cache.",
                    "sub_points": ["Use TTL"],
                    "tags": ["cache", "guide"],
                    "source_refs": ["01.png", "02.png"],
                },
                {
                    "category": "Instructions",
                    "title": "Setup",
                    "summary": "Configure the cache.",
                    "sub_points": [],
                    "tags": [],
                    "source_refs": ["01.png"],
                },
            ],
        }

    def test_render_bundle_markdown_en(self):
        md = render_bundle_markdown(self._bundle(), sources=["02.png", "01.png", "01.png"], language="en")
        self.assertTrue(md.startswith("---\n"))
        self.assertIn('title: "System Design Guide"', md)
        self.assertIn('sources: ["02.png", "01.png"]', md)
        self.assertIn('categories: ["Concept", "Instructions", "Pitfall"]', md)
        self.assertIn('tags: ["system-design", "guide", "queues", "cache"]', md)
        self.assertIn('kind: "bundle"', md)
        self.assertIn("schema_version: 1", md)
        body = md.split("---\n\n", 1)[1]
        self.assertTrue(body.startswith("# System Design Guide\n"))
        self.assertIn("A short overview.", body)
        # Category headings follow the logical order, not the input item order.
        self.assertLess(body.index("## Concept"), body.index("## Instructions"))
        self.assertLess(body.index("## Instructions"), body.index("## Pitfall"))
        self.assertIn("### Caching", body)
        self.assertIn("*Sources: 01.png, 02.png*", body)
        self.assertIn("- Use TTL", body)
        self.assertIn("*Sources: 02.png*", body)

    def test_render_bundle_markdown_es_and_empty(self):
        md = render_bundle_markdown(self._bundle(), sources=["01.png"], language="es")
        body = md.split("---\n\n", 1)[1]
        self.assertIn("## Concepto", body)
        self.assertIn("## Instrucciones", body)
        self.assertIn("## Error común", body)
        self.assertIn("*Fuentes: 01.png, 02.png*", body)
        empty = render_bundle_markdown({"title": "", "items": [], "tags": []}, sources=[], language="en")
        self.assertIn("# Topic Guide", empty)
        self.assertIn("categories: []", empty)


class PromptTests(unittest.TestCase):
    def test_screenshot_and_bundle_prompts(self):
        img_prompt = build_image_agent_prompt(
            "SCREENSHOT RULES",
            image_path=Path("work/img.jpg"),
            source_name="shot.png",
            captured_at="2026-01-01T00:00:00",
            output_language="es",
            repair_error="bad json",
        )
        self.assertIn("SCREENSHOT RULES", img_prompt)
        self.assertIn("OUTPUT LANGUAGE (Spanish / Español)", img_prompt)
        self.assertIn("PREVIOUS ATTEMPT ERROR: bad json", img_prompt)
        payload = json.loads(img_prompt.split("INPUT DATA:\n", 1)[1])
        self.assertEqual(payload["source_name"], "shot.png")
        self.assertEqual(payload["allowed_categories"], sorted(ALLOWED_CATEGORIES))
        self.assertIn("image_file", payload)

        items = [{"source": "01.png", "category": "Concept", "title": "T", "summary": "S", "sub_points": [], "tags": []}]
        bundle_prompt = build_bundle_agent_prompt(
            "BUNDLE RULES",
            bundle_name="topic",
            items=items,
            sources=["01.png", "02.png"],
            output_language="en",
        )
        self.assertIn("BUNDLE RULES", bundle_prompt)
        self.assertIn("OUTPUT LANGUAGE (English)", bundle_prompt)
        b_payload = json.loads(bundle_prompt.split("INPUT DATA:\n", 1)[1])
        self.assertEqual(b_payload["bundle_name"], "topic")
        self.assertEqual(b_payload["sources"], ["01.png", "02.png"])
        self.assertEqual(b_payload["items"][0]["source"], "01.png")

        prompt_files = [Path("prompts/screenshot_final.md"), Path("prompts/bundle_final.md")]
        for path in prompt_files:
            text = path.read_text(encoding="utf-8")
            self.assertIn("NEVER describe or narrate what is visible", text)
            self.assertIn("Use ONLY these exact category values", text)


class RunBundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_bundle_"))
        self.bundle_dir = self.tmp / "inputs" / "topic"
        self.bundle_dir.mkdir(parents=True)
        make_image(self.bundle_dir / "01.png", variant=0)
        make_image(self.bundle_dir / "02.png", variant=1)
        make_image(self.bundle_dir / "01_dup.png", variant=0)
        self.work = self.tmp / "work"
        self.output = self.tmp / "output"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, fake, **overrides):
        params = dict(
            bundle_name="topic",
            work_root=self.work,
            output_root=self.output,
            image_instructions="SCREENSHOT RULES",
            bundle_instructions="BUNDLE RULES",
            output_language="en",
            model=None,
            attach=None,
            max_width=1280,
            hash_threshold=5,
            max_retries=1,
            force_rechunk=False,
            events_jsonl=False,
        )
        params.update(overrides)
        with mock.patch.object(images, "invoke_opencode", fake), mock.patch.object(bundle, "invoke_opencode", fake):
            return bundle.run_bundle_job(self.bundle_dir, **params)

    def test_run_bundle_job_two_pass_outputs_events_and_artifacts(self):
        fake = FakeOpenCode()
        events = []
        result = self._run(fake, emit=events.append)
        self.assertEqual(len(fake.calls), 3)  # 2 kept images pass 1 + 1 pass 2
        self.assertEqual(fake.pass2_calls, 1)
        self.assertEqual(result["kind"], "image_bundle")
        self.assertEqual(result["bundle_name"], "topic")
        self.assertEqual(result["images"], 3)
        self.assertEqual(result["sources"], 2)
        self.assertEqual(result["items_pass1"], 2)
        self.assertEqual(result["items"], 1)
        md_path = self.output / "topic-guide.md"
        self.assertEqual(result["md_path"], str(md_path))
        self.assertEqual(result["output_name"], "topic-guide.md")
        self.assertEqual(result["title_slug"], "topic-guide")
        md = md_path.read_text(encoding="utf-8")
        self.assertIn('title: "Topic Guide"', md)
        self.assertIn('sources: ["01.png", "02.png"]', md)
        self.assertIn('categories: ["Concept"]', md)
        self.assertIn("# Topic Guide", md)
        self.assertIn("### Core concept", md)
        self.assertIn("*Sources: 01.png, 02.png*", md)

        work_dir = self.work / "bundles" / "topic"
        for name in ("items_pass1.json", "bundle.json", "bundle_result.json", "bundle_meta.json", "trajectory.json", "trajectory.md", "bundle_raw_attempt_0.txt"):
            self.assertTrue((work_dir / name).exists(), name)
        self.assertEqual(len(list((work_dir / "items").iterdir())), 2)

        traj = json.loads((work_dir / "trajectory.json").read_text(encoding="utf-8"))
        self.assertEqual(traj["kind"], "image_bundle")
        self.assertEqual(traj["image_count"], 3)
        self.assertEqual(traj["kept_image_count"], 2)
        self.assertEqual(traj["pass1_item_count"], 2)
        self.assertEqual(traj["merged_item_count"], 1)
        self.assertEqual(traj["sources_used"], ["image (01.png)", "image (02.png)"])
        self.assertIn("duplicate image: 01_dup.png (matches 01.png)", traj["sources_ignored"])
        self.assertEqual(traj["duplicates"][0]["source"], "01_dup.png")
        self.assertTrue(any("Skipped duplicate image(s) via pHash" in d for d in traj["key_decisions"]))
        self.assertTrue(any("[bundle] merged overlapping items" in d for d in traj["key_decisions"]))
        self.assertTrue(any("[01.png] extracted from 01.png" in d for d in traj["key_decisions"]))
        self.assertEqual(traj["output_language"], "en")
        self.assertEqual(traj["pipeline_version"], bs.PIPELINE_VERSION)
        self.assertIn("prompt_sha256", traj)
        self.assertIn("bundle_prompt_sha256", traj)
        self.assertEqual(traj["item_rationales"][0]["source"], "01.png")
        self.assertEqual(traj["merged_item_rationales"][0]["title"], "Core concept")
        self.assertEqual(traj["output_file"], "topic-guide.md")
        self.assertEqual(traj["output_slug"], "topic-guide")
        self.assertEqual(traj["filename_mode"], "content")

        names = [event["event"] for event in events]
        for expected in (
            "run_started", "bundle_plan", "image_duplicate_skipped", "image_prepare_started",
            "image_extraction_completed", "bundle_pass1_item_done", "bundle_pass1_completed",
            "bundle_pass2_attempt", "bundle_pass2_completed", "artifacts_written", "run_completed",
        ):
            self.assertIn(expected, names)
        self.assertEqual(events[-1]["event"], "run_completed")
        self.assertEqual(events[-1]["kind"], "image_bundle")
        self.assertEqual(names.count("bundle_pass1_item_done"), 2)

    def test_run_bundle_job_reuses_caches_and_invalidates(self):
        fake = FakeOpenCode()
        with mock.patch.object(images, "invoke_opencode", fake), mock.patch.object(bundle, "invoke_opencode", fake):
            first = bundle.run_bundle_job(
                self.bundle_dir, bundle_name="topic", work_root=self.work, output_root=self.output,
                image_instructions="SCREENSHOT RULES", bundle_instructions="BUNDLE RULES", max_retries=1,
            )
        self.assertEqual(len(fake.calls), 3)
        first_md = Path(first["md_path"]).read_text(encoding="utf-8")

        # Matching caches: no OpenCode calls at all.
        fail = mock.Mock(side_effect=AssertionError("should not invoke OpenCode"))
        buf = io.StringIO()
        with mock.patch.object(images, "invoke_opencode", fail), mock.patch.object(bundle, "invoke_opencode", fail):
            with redirect_stdout(buf):
                second = bundle.run_bundle_job(
                    self.bundle_dir, bundle_name="topic", work_root=self.work, output_root=self.output,
                    image_instructions="SCREENSHOT RULES", bundle_instructions="BUNDLE RULES", max_retries=1,
                )
        self.assertEqual(fail.call_count, 0)
        self.assertTrue(second["cache_hit"])
        self.assertEqual(Path(second["md_path"]).read_text(encoding="utf-8"), first_md)
        self.assertIn("Reused cached merge", buf.getvalue())

        # Changing the bundle prompt only invalidates pass 2.
        fake2 = FakeOpenCode()
        with mock.patch.object(images, "invoke_opencode", fake2), mock.patch.object(bundle, "invoke_opencode", fake2):
            bundle.run_bundle_job(
                self.bundle_dir, bundle_name="topic", work_root=self.work, output_root=self.output,
                image_instructions="SCREENSHOT RULES", bundle_instructions="BUNDLE RULES v2", max_retries=1,
            )
        self.assertEqual(len(fake2.calls), 1)
        self.assertEqual(fake2.pass2_calls, 1)

        # --force-rechunk ignores matching caches (pass 1 x2 + pass 2).
        fake3 = FakeOpenCode()
        with mock.patch.object(images, "invoke_opencode", fake3), mock.patch.object(bundle, "invoke_opencode", fake3):
            bundle.run_bundle_job(
                self.bundle_dir, bundle_name="topic", work_root=self.work, output_root=self.output,
                image_instructions="SCREENSHOT RULES", bundle_instructions="BUNDLE RULES v2", max_retries=1,
                force_rechunk=True,
            )
        self.assertEqual(len(fake3.calls), 3)

    def test_run_bundle_job_pass2_retries_unknown_source_ref(self):
        bad = bundle_response(items=[{
            "category": "Concept", "title": "Bad ref", "summary": "S", "source_refs": ["nope.png"],
        }])
        fake = FakeOpenCode(pass2_script=[bad])
        result = self._run(fake, max_retries=1)
        self.assertEqual(len(fake.calls), 4)  # 2 pass-1 + 2 pass-2
        self.assertIn("PREVIOUS ATTEMPT ERROR", fake.calls[-1])
        self.assertIn("unknown source_ref", fake.calls[-1])
        self.assertEqual(result["items"], 1)
        work_dir = self.work / "bundles" / "topic"
        self.assertTrue((work_dir / "bundle_raw_attempt_0.txt").exists())
        self.assertTrue((work_dir / "bundle_raw_attempt_1.txt").exists())

        # All-pass-2-invalid raises.
        fresh = self.tmp / "fresh" / "topic"
        shutil.copytree(self.bundle_dir, fresh)
        fake2 = FakeOpenCode(pass2_script=[bad, bad])
        with mock.patch.object(images, "invoke_opencode", fake2), mock.patch.object(bundle, "invoke_opencode", fake2):
            with self.assertRaises(RuntimeError):
                bundle.run_bundle_job(
                    fresh, bundle_name="topic", work_root=self.work / "f", output_root=self.output / "f",
                    image_instructions="SCREENSHOT RULES", bundle_instructions="BUNDLE RULES", max_retries=1,
                )

    def test_run_bundle_job_cancel_between_items(self):
        cancel = threading.Event()
        fake = FakeOpenCode(cancel_event=cancel, cancel_after_first=True)
        events = []
        with self.assertRaises(bs.PipelineCancelled):
            self._run(fake, cancel_event=cancel, emit=events.append, max_workers=1)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(events[-1]["event"], "run_cancelled")
        self.assertEqual(events[-1]["kind"], "image_bundle")
        self.assertEqual(len(list((self.work / "bundles" / "topic" / "items").iterdir())), 1)

    def test_run_bundle_job_language_prompt_and_empty_items(self):
        # Spanish language rule reaches both pass 1 and pass 2 prompts.
        fake = FakeOpenCode()
        self._run(fake, output_language="es")
        self.assertTrue(all("OUTPUT LANGUAGE (Spanish / Español)" in call for call in fake.calls))
        md = (self.output / "topic-guide.md").read_text(encoding="utf-8")
        self.assertIn("## Concepto", md)  # localized category heading
        self.assertIn("*Fuentes: 01.png, 02.png*", md)

        # Pass 1 returning zero items skips pass 2 cleanly.
        empty_dir = self.tmp / "empty_bundle"
        empty_dir.mkdir()
        make_image(empty_dir / "only.png", variant=0)
        fake_empty = FakeOpenCode()
        with mock.patch.object(images, "invoke_opencode", lambda *a, **k: json.dumps({"note_title": "x", "items": [], "trajectory": {}})), \
                mock.patch.object(bundle, "invoke_opencode", fake_empty):
            result = bundle.run_bundle_job(
                empty_dir, bundle_name="empty_bundle", work_root=self.work, output_root=self.output,
                image_instructions="SCREENSHOT RULES", bundle_instructions="BUNDLE RULES", max_retries=1,
            )
        self.assertEqual(fake_empty.pass2_calls, 0)
        self.assertEqual(result["items"], 0)
        self.assertEqual(result["items_pass1"], 0)
        self.assertTrue((self.output / "empty-bundle.md").exists())

    def test_run_bundle_job_requires_images(self):
        empty = self.tmp / "noimages"
        empty.mkdir()
        with self.assertRaises(ValueError):
            bundle.run_bundle_job(
                empty, work_root=self.work, output_root=self.output,
                image_instructions="R", bundle_instructions="B",
            )


class BundleCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_bundle_cli_"))
        self.inputs = self.tmp / "inputs"
        self.inputs.mkdir()
        make_image(self.inputs / "loose.png", variant=2)
        make_image(self.inputs / "loose_dup.png", variant=2)
        make_image(self.inputs / "topic" / "01.png", variant=0)
        make_image(self.inputs / "topic" / "02.png", variant=1)
        make_image(self.inputs / "topic" / "nested" / "03.png", variant=3)
        make_image(self.inputs / "mixed" / "only.png", variant=4)
        (self.inputs / "mixed" / "clip.mp4").write_bytes(b"fake video")
        (self.inputs / "videos_only").mkdir()
        (self.inputs / "videos_only" / "clip.mp4").write_bytes(b"fake video")
        self.work = self.tmp / "work"
        self.output = self.tmp / "output"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _argv(self, *extra):
        return [
            "build_storyboard.py",
            "--inputs-dir", str(self.inputs),
            "--input-type", "image",
            "--work-dir", str(self.work),
            "--output-dir", str(self.output),
            "--hash-threshold", "5",
            *extra,
        ]

    def test_bundle_mode_subfolders_and_loose_images(self):
        fake = FakeOpenCode()
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", self._argv("--batch-mode", "bundle")), \
                mock.patch.object(images, "invoke_opencode", fake), \
                mock.patch.object(bundle, "invoke_opencode", fake), \
                redirect_stdout(buf):
            bs.main()
        output = buf.getvalue()
        self.assertIn("ignoring 1 video file(s) inside bundle", output)
        self.assertIn("Skipping videos_only", output)

        # Loose images are individual notes; duplicate loose image skipped.
        self.assertTrue((self.output / "loose-note.md").exists())
        self.assertFalse((self.output / "loose.md").exists())
        self.assertFalse((self.output / "loose-note-2.md").exists())
        # Each image subfolder becomes one bundle markdown; videos ignored.
        self.assertTrue((self.output / "topic-guide.md").exists())
        self.assertTrue((self.output / "mixed-guide.md").exists())
        self.assertFalse((self.output / "topic.md").exists())
        self.assertFalse((self.output / "videos_only.md").exists())
        self.assertFalse((self.output / "01-note.md").exists())
        topic_md = (self.output / "topic-guide.md").read_text(encoding="utf-8")
        self.assertIn('sources: ["01.png", "02.png", "nested/03.png"]', topic_md)
        self.assertIn('kind: "bundle"', topic_md)

        # Pass 1 processed 3 images in topic + 1 in mixed + 1 loose = 5; pass 2 for 2 bundles = 2.
        self.assertEqual(fake.pass2_calls, 2)
        self.assertEqual(len(fake.calls), 7)

    def test_per_file_mode_recursive_images_flatten_nested_names(self):
        fake = FakeOpenCode()
        with mock.patch.object(sys, "argv", self._argv("--batch-mode", "per-file")), \
                mock.patch.object(images, "invoke_opencode", fake), \
                mock.patch.object(bundle, "invoke_opencode", fake):
            bs.main()
        self.assertTrue((self.output / "loose-note.md").exists())
        self.assertTrue((self.output / "01-note.md").exists())
        self.assertTrue((self.output / "02-note.md").exists())
        self.assertTrue((self.output / "03-note.md").exists())
        self.assertTrue((self.output / "only-note.md").exists())
        self.assertFalse((self.output / "topic-guide.md").exists())
        self.assertEqual(fake.pass2_calls, 0)

    def test_output_format_md_rejects_video_inputs(self):
        (self.inputs / "clip.mp4").write_bytes(b"fake")
        argv = [
            "build_storyboard.py",
            "--inputs-dir", str(self.inputs),
            "--output-format", "md",
            "--input-type", "video",
            "--work-dir", str(self.work),
            "--output-dir", str(self.output),
        ]
        with mock.patch.object(sys, "argv", argv):
            with self.assertRaises(SystemExit) as ctx:
                bs.main()
        self.assertEqual(ctx.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
