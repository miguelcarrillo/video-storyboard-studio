import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

import build_storyboard as bs
import pipeline.bundle as bundle
import pipeline.images as images
from pipeline.service import (
    BundleJobRequest,
    ImageJobRequest,
    job_events,
    load_job_state,
    list_bundle_dirs,
    list_inputs,
    run_bundle_job,
    run_image_job,
)


def make_image(path: Path, variant: int = 0):
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (200, 140), (245, 245, 245))
    d = ImageDraw.Draw(im)
    if variant == 0:
        d.rectangle((20, 20, 100, 90), fill=(98, 210, 111))
    else:
        d.ellipse((30, 20, 170, 120), fill=(232, 131, 77))
    im.save(path)


def image_payload(source="one.png"):
    return json.dumps({
        "note_title": "Image note",
        "items": [{
            "category": "Concept",
            "title": "Takeaway",
            "summary": "Short takeaway.",
            "sub_points": ["a"],
            "tags": ["tag"],
            "selection_rationale": "r",
        }],
        "trajectory": {"key_decisions": ["one item"], "uncertainties": []},
    })


def bundle_payload(refs):
    return json.dumps({
        "title": "Bundle title",
        "overall_summary": "Overview.",
        "tags": ["bundle"],
        "items": [{
            "category": "Concept",
            "title": "Merged takeaway",
            "summary": "Merged summary.",
            "sub_points": [],
            "tags": ["tag"],
            "source_refs": refs,
            "selection_rationale": "merged",
        }],
        "trajectory": {"key_decisions": ["merged"], "uncertainties": []},
    })


class ServiceMediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_service_media_"))
        self.inputs = self.tmp / "inputs"
        self.inputs.mkdir()
        make_image(self.inputs / "one.png", 0)
        make_image(self.inputs / "bundle" / "01.png", 0)
        make_image(self.inputs / "bundle" / "02.png", 1)
        (self.inputs / "clip.mp4").write_bytes(b"")
        (self.inputs / "empty_dir").mkdir()
        self.work = self.tmp / "work"
        self.output = self.tmp / "output"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_list_inputs_and_bundle_dirs(self):
        self.assertEqual([p.name for p in list_inputs(self.inputs)], ["clip.mp4", "one.png"])
        self.assertEqual([p.name for p in list_bundle_dirs(self.inputs)], ["bundle"])
        only_images = [p.name for p in list_inputs(self.inputs, extensions=images.IMAGE_EXTS)]
        self.assertEqual(only_images, ["one.png"])

    def test_run_image_job_persists_state_and_events(self):
        request = ImageJobRequest(
            image_path=self.inputs / "one.png",
            work_root=self.work,
            output_root=self.output,
            base_instructions="SCREENSHOT RULES",
            output_language="en",
        )
        received = []
        with mock.patch.object(images, "invoke_opencode", lambda *a, **k: image_payload()):
            result = run_image_job(request, job_id="img-job-1", emit=received.append)
        self.assertEqual(result["job_id"], "img-job-1")
        self.assertEqual(result["kind"], "image_note")
        self.assertEqual(result["items"], 1)
        self.assertTrue(Path(result["md_path"]).exists())
        state = load_job_state(self.work, "img-job-1")
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["kind"], "image_note")
        self.assertEqual(state["md_path"], result["md_path"])
        self.assertEqual(state["items"], 1)
        self.assertTrue(state["trajectory_path"])
        self.assertTrue(Path(state["trajectory_path"]).exists())
        events = job_events(self.work, "img-job-1")
        self.assertEqual(events, received)
        self.assertEqual(events[-1]["event"], "job_completed")
        self.assertEqual(events[-1]["kind"], "image_note")
        names = [e["event"] for e in events]
        for expected in ("run_started", "image_extraction_completed", "artifacts_written", "run_completed"):
            self.assertIn(expected, names)

    def test_run_image_job_cancel_and_failure(self):
        request = ImageJobRequest(
            image_path=self.inputs / "one.png",
            work_root=self.work,
            output_root=self.output,
            base_instructions="RULES",
        )
        cancel = threading.Event()
        cancel.set()
        with mock.patch.object(images, "invoke_opencode", lambda *a, **k: self.fail("no call")):
            with self.assertRaises(bs.PipelineCancelled):
                run_image_job(request, job_id="img-cancel-1", cancel_event=cancel)
        state = load_job_state(self.work, "img-cancel-1")
        self.assertEqual(state["status"], "cancelled")
        self.assertEqual(job_events(self.work, "img-cancel-1")[-1]["event"], "job_cancelled")

        with mock.patch.object(images, "invoke_opencode", lambda *a, **k: "bad"):
            with self.assertRaises(RuntimeError):
                run_image_job(request, job_id="img-fail-1")
        state = load_job_state(self.work, "img-fail-1")
        self.assertEqual(state["status"], "failed")
        self.assertIn("Failed to analyze image", state["error"])
        events = job_events(self.work, "img-fail-1")
        self.assertIn("run_failed", [e["event"] for e in events])
        self.assertEqual(events[-1]["event"], "job_failed")

    def test_run_bundle_job_persists_state_and_events(self):
        request = BundleJobRequest(
            bundle_dir=self.inputs / "bundle",
            work_root=self.work,
            output_root=self.output,
            image_instructions="SCREENSHOT RULES",
            bundle_instructions="BUNDLE RULES",
            output_language="en",
        )
        calls = []

        def fake_image(prompt, run_dir, workdir, model, attach, **kwargs):
            calls.append("image")
            payload = json.loads(prompt.split("INPUT DATA:\n", 1)[1])
            return image_payload(payload["source_name"])

        def fake_bundle(prompt, run_dir, workdir, model, attach, **kwargs):
            calls.append("bundle")
            payload = json.loads(prompt.split("INPUT DATA:\n", 1)[1])
            return bundle_payload(payload["sources"][:2])

        received = []
        with mock.patch.object(images, "invoke_opencode", fake_image), \
                mock.patch.object(bundle, "invoke_opencode", fake_bundle):
            result = run_bundle_job(request, job_id="bundle-job-1", emit=received.append)
        self.assertEqual(result["job_id"], "bundle-job-1")
        self.assertEqual(result["kind"], "image_bundle")
        self.assertEqual(result["items"], 1)
        self.assertEqual(calls, ["image", "image", "bundle"])
        self.assertTrue(Path(result["md_path"]).exists())
        state = load_job_state(self.work, "bundle-job-1")
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["kind"], "image_bundle")
        self.assertEqual(state["md_path"], result["md_path"])
        self.assertEqual(state["items"], 1)
        self.assertEqual(state["storyboard_path"], str(self.work / "bundles" / "bundle" / "bundle.json"))
        self.assertEqual(state["trajectory_path"], str(self.work / "bundles" / "bundle" / "trajectory.json"))
        events = job_events(self.work, "bundle-job-1")
        self.assertEqual(events, received)
        self.assertEqual(events[-1]["event"], "job_completed")
        self.assertEqual(events[-1]["kind"], "image_bundle")
        names = [e["event"] for e in events]
        for expected in ("bundle_plan", "bundle_pass1_completed", "bundle_pass2_completed", "run_completed"):
            self.assertIn(expected, names)

    def test_run_bundle_job_requires_images(self):
        request = BundleJobRequest(
            bundle_dir=self.inputs / "empty_dir",
            work_root=self.work,
            output_root=self.output,
            image_instructions="R",
            bundle_instructions="B",
        )
        with self.assertRaises(ValueError):
            run_bundle_job(request, job_id="bundle-fail-1")
        state = load_job_state(self.work, "bundle-fail-1")
        self.assertEqual(state["status"], "failed")
        self.assertIn("No images found", state["error"])


if __name__ == "__main__":
    unittest.main()
