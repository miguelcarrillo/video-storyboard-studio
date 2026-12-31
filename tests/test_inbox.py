import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

from pipeline import inbox
from pipeline import inbox_cli
from pipeline.errors import PipelineCancelled
from pipeline.schema import normalized_item_from_moment
from pipeline.wiki import parse_wiki_note


def make_image(path: Path, variant: int = 0):
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (200, 140), (245, 245, 245))
    draw = ImageDraw.Draw(im)
    if variant == 0:
        draw.rectangle((20, 20, 100, 90), fill=(98, 210, 111))
    else:
        draw.ellipse((30, 20, 170, 120), fill=(232, 131, 77))
    im.save(path)


class InboxUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_inbox_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _root(self, name: str) -> Path:
        root = self.tmp / name
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _request(self, root: Path, **overrides) -> inbox.InboxRequest:
        params = {"root": root, "quiet": True}
        params.update(overrides)
        return inbox.InboxRequest(**params)

    def test_discover_inbox_items(self):
        inbox_dir = self.tmp / "inbox"
        (inbox_dir / "backend-development" / "topic" / "sub").mkdir(parents=True)
        (inbox_dir / "backend-development" / "video_dir").mkdir(parents=True)
        (inbox_dir / "unclassified").mkdir(parents=True)
        (inbox_dir / "backend-development" / "loose.png").write_bytes(b"a")
        (inbox_dir / "backend-development" / "clip.mp4").write_bytes(b"b")
        (inbox_dir / "backend-development" / "topic" / "01.png").write_bytes(b"c")
        (inbox_dir / "backend-development" / "topic" / "sub" / "02.jpg").write_bytes(b"d")
        (inbox_dir / "backend-development" / "video_dir" / "nested.mp4").write_bytes(b"e")
        (inbox_dir / "backend-development" / "notes.txt").write_text("ignored", encoding="utf-8")
        (inbox_dir / "unclassified" / "shot.jpg").write_bytes(b"f")
        (inbox_dir / "root.png").write_bytes(b"g")
        (inbox_dir / ".hidden.png").write_bytes(b"h")
        (inbox_dir / "empty_dir").mkdir()

        items = inbox.discover_inbox_items(inbox_dir)
        by_key = {item["key"]: item for item in items}
        self.assertEqual(sorted(by_key), [
            "backend-development/clip.mp4",
            "backend-development/loose.png",
            "backend-development/topic",
            "backend-development/video_dir/nested.mp4",
            "root.png",
            "unclassified/shot.jpg",
        ])
        self.assertEqual(by_key["backend-development/clip.mp4"]["kind"], "video")
        self.assertEqual(by_key["backend-development/loose.png"]["kind"], "image")
        self.assertEqual(by_key["backend-development/topic"]["kind"], "bundle")
        self.assertEqual(by_key["backend-development/topic"]["explicit_domain"], "backend-development")
        self.assertEqual(by_key["backend-development/video_dir/nested.mp4"]["kind"], "video")
        self.assertEqual(by_key["backend-development/video_dir/nested.mp4"]["explicit_domain"], "backend-development")
        self.assertIsNone(by_key["unclassified/shot.jpg"]["explicit_domain"])
        self.assertEqual(by_key["root.png"]["kind"], "image")
        self.assertIsNone(by_key["root.png"]["explicit_domain"])
        self.assertEqual(inbox.discover_inbox_items(self.tmp / "missing"), [])

    def test_process_inbox_accepts_explicit_items_without_copying(self):
        root = self._root("hub-explicit")
        request = self._request(root, archive=False)
        inbox.init_hub(request)
        external = self.tmp / "external" / "fastapi-shot.png"
        external.parent.mkdir(parents=True, exist_ok=True)
        external.write_bytes(b"external-image")
        item = {
            "key": "external/fastapi-shot.png",
            "relative_path": "fastapi-shot.png",
            "path": external,
            "kind": "image",
            "explicit_domain": "backend-development",
            "name": "fastapi-shot.png",
        }
        calls = []

        def fake_extract(extract_item, req, item_root, emit, cancel_event):
            calls.append(extract_item["key"])
            emit({"event": "run_started", "ts": "2026-01-01T00:00:00", "kind": extract_item["kind"]})
            item_root.mkdir(parents=True, exist_ok=True)
            trajectory = item_root / "trajectory.json"
            trajectory.write_text(json.dumps({"item": extract_item["key"]}), encoding="utf-8")
            return {
                "kind": "image",
                "title": "Explicit External Screenshot",
                "items": [{
                    "category": "Concept",
                    "title": "Explicit External Screenshot",
                    "summary": "Processed directly from an external path.",
                    "sub_points": ["No inbox copy"],
                    "tags": ["fastapi"],
                }],
                "trajectory_path": str(trajectory),
                "work_dir": str(item_root),
            }

        with mock.patch.object(inbox, "_extract_item", fake_extract):
            summary = inbox.process_inbox(request, items=[item])
        self.assertEqual(summary["processed"], 1)
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(calls, ["external/fastapi-shot.png"])
        self.assertTrue(external.is_file())
        self.assertTrue((root / "domains" / "backend-development" / "wiki" / "Explicit External Screenshot.md").is_file())
        self.assertEqual(list((root / "inbox").rglob("*.png")), [])
        state = inbox.load_state(request.state_path)
        entry = next(iter(state["items"].values()))
        self.assertEqual(entry["domain"], "backend-development")
        self.assertEqual(entry["routed_by"], "explicit")

    def test_context_index_parsing_and_domain_routing(self):
        index = inbox.parse_context_index("""
# Context Index

## Domains

- `backend-development` — APIs, databases, FastAPI, SQL, deployment.
- `video-production`: ffmpeg, animation, audio, YouTube.
| digital-business | SaaS, pricing, marketing, product |
- `plain-domain` - custom keyword token

## writing
Research, essays and outlines.
""")
        self.assertIn("backend-development", index)
        self.assertIn("video-production", index)
        self.assertIn("digital-business", index)
        self.assertIn("plain-domain", index)
        self.assertIn("writing", index)
        self.assertIn("fastapi", index["backend-development"]["keywords"])
        self.assertIn("pricing", index["digital-business"]["keywords"])
        self.assertIn("essays", index["writing"]["keywords"])

        self.assertEqual(
            inbox.classify_domain("FastAPI SQL database screenshot", index),
            "backend-development",
        )
        self.assertEqual(
            inbox.classify_domain("ffmpeg animation pipeline", index),
            "video-production",
        )
        self.assertEqual(inbox.classify_domain("totally unknown topic xyz", index), "unclassified")
        self.assertEqual(
            inbox.classify_domain("totally unknown topic xyz", index, default="inbox"),
            "inbox",
        )
        self.assertEqual(inbox.classify_domain("anything", {}), "unclassified")

        # Default scaffold parses into the documented example domains.
        default_index = inbox.parse_context_index(inbox.DEFAULT_CONTEXT_INDEX_TEMPLATE)
        self.assertEqual(
            inbox.classify_domain("fastapi dependency injection screenshot", default_index),
            "backend-development",
        )

    def test_process_inbox_idempotent_update_routing_and_logs(self):
        root = self._root("hub")
        request = self._request(root)
        inbox.init_hub(request, domains=None)
        # The starter index from init_hub without explicit domains includes keyword examples.
        (root / "inbox" / "backend-development" / "topic").mkdir(parents=True)
        (root / "inbox" / "unclassified").mkdir(parents=True)
        (root / "inbox" / "backend-development" / "one.png").write_bytes(b"img-one")
        (root / "inbox" / "backend-development" / "topic" / "a.png").write_bytes(b"img-topic")
        (root / "inbox" / "unclassified" / "fastapi shot.png").write_bytes(b"img-fastapi")
        (root / "inbox" / "unclassified" / "unknown.png").write_bytes(b"img-unknown")

        payloads = {
            "backend-development/one.png": {
                "title": "Dependency Injection",
                "summary": "Inject dependencies.",
                "points": ["Use Depends"],
                "tags": ["fastapi", "python"],
                "category": "Concept",
            },
            "unclassified/fastapi shot.png": {
                "title": "FastAPI Routing",
                "summary": "Route requests.",
                "points": ["APIRouter"],
                "tags": ["fastapi"],
                "category": "Instructions",
            },
            "unclassified/unknown.png": {
                "title": "Mystery Note",
                "summary": "Unclassified note.",
                "points": [],
                "tags": ["mystery"],
                "category": "Concept",
            },
        }
        calls = []

        def fake_extract(item, req, item_root, emit, cancel_event):
            calls.append(item["key"])
            emit({"event": "run_started", "ts": "2026-01-01T00:00:00", "kind": item["kind"]})
            item_root.mkdir(parents=True, exist_ok=True)
            trajectory = item_root / "trajectory.json"
            trajectory.write_text(json.dumps({"item": item["key"], "kind": item["kind"]}), encoding="utf-8")
            if item["kind"] == "bundle":
                return {
                    "kind": "bundle",
                    "title": "SQL Bundle",
                    "items": [
                        {
                            "category": "Concept", "title": "SQL Transactions",
                            "summary": "Use transactions.", "sub_points": ["ACID"],
                            "tags": ["sql"], "source_refs": ["a.png"],
                        },
                        {
                            "category": "Pitfall", "title": "SQL Indexing Traps",
                            "summary": "Avoid redundant indexes.", "sub_points": ["EXPLAIN"],
                            "tags": ["sql", "performance"], "source_refs": ["a.png"],
                        },
                    ],
                    "trajectory_path": str(trajectory),
                    "work_dir": str(item_root),
                }
            payload = payloads[item["key"]]
            return {
                "kind": "image",
                "title": payload["title"],
                "items": [{
                    "category": payload["category"],
                    "title": payload["title"],
                    "summary": payload["summary"],
                    "sub_points": payload["points"],
                    "tags": payload["tags"],
                }],
                "trajectory_path": str(trajectory),
                "work_dir": str(item_root),
            }

        received = []
        with mock.patch.object(inbox, "_extract_item", fake_extract):
            summary = inbox.process_inbox(request, emit=received.append)
        self.assertEqual(summary["processed"], 4)
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(summary["archived"], 4)
        self.assertEqual(summary["wiki_notes"], 5)
        self.assertEqual(calls, [
            "backend-development/one.png",
            "backend-development/topic",
            "unclassified/fastapi shot.png",
            "unclassified/unknown.png",
        ])
        # Inbox raw files were archived; only empty directories remain.
        self.assertEqual(list((root / "inbox").rglob("*.*")), [])
        self.assertTrue((root / "processed" / "backend-development" / "one.png").is_file())
        self.assertTrue((root / "processed" / "backend-development" / "topic" / "a.png").is_file())
        # Unclassified fastapi shot was auto-routed by keyword, unknown fell back.
        self.assertTrue((root / "processed" / "backend-development" / "fastapi shot.png").is_file())
        self.assertTrue((root / "processed" / "unclassified" / "unknown.png").is_file())
        self.assertFalse((root / "processed" / "unclassified" / "fastapi shot.png").exists())

        state = inbox.load_state(root / "state.json")
        self.assertEqual(state["version"], inbox.STATE_VERSION)
        by_source = {entry["source_path"]: entry for entry in state["items"].values()}
        for key, entry in state["items"].items():
            self.assertEqual(key, inbox.state_item_key(entry["kind"], entry["sha256"]))
        self.assertEqual(by_source["backend-development/one.png"]["domain"], "backend-development")
        self.assertEqual(by_source["backend-development/one.png"]["routed_by"], "explicit")
        self.assertEqual(by_source["unclassified/fastapi shot.png"]["domain"], "backend-development")
        self.assertEqual(by_source["unclassified/fastapi shot.png"]["routed_by"], "auto")
        self.assertEqual(by_source["unclassified/unknown.png"]["domain"], "unclassified")
        self.assertEqual(by_source["unclassified/unknown.png"]["routed_by"], "fallback")
        self.assertEqual(by_source["backend-development/topic"]["processed_path"], "processed/backend-development/topic")

        backend_wiki = root / "domains" / "backend-development" / "wiki"
        backend_titles = sorted(p.stem for p in backend_wiki.glob("*.md"))
        self.assertEqual(backend_titles, [
            "Dependency Injection",
            "FastAPI Routing",
            "SQL Indexing Traps",
            "SQL Transactions",
        ])
        unknown_wiki = root / "domains" / "unclassified" / "wiki"
        self.assertEqual([p.stem for p in unknown_wiki.glob("*.md")], ["Mystery Note"])
        sql_note = parse_wiki_note(backend_wiki / "SQL Transactions.md")
        self.assertIn("sources: a.png", sql_note["sources"][0])
        # Shared fastapi tag created a valid reciprocal wikilink.
        di_note = parse_wiki_note(backend_wiki / "Dependency Injection.md")
        self.assertIn("FastAPI Routing", di_note["related"])
        self.assertIn("[[FastAPI Routing]]", (backend_wiki / "Dependency Injection.md").read_text(encoding="utf-8"))
        # Provenance logs exist inside work/_logs (trajectory, events, run metadata).
        logs_root = root / "work" / "_logs"
        log_dirs = sorted({p.parent for p in logs_root.rglob("run.json")})
        self.assertEqual(len(log_dirs), 4)
        for log_dir in log_dirs:
            self.assertTrue((log_dir / "run.json").is_file(), log_dir)
            self.assertTrue((log_dir / "events.jsonl").is_file(), log_dir)
            self.assertTrue((log_dir / "trajectory.json").is_file(), log_dir)
            events = [json.loads(line) for line in (log_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(events[0]["event"], "run_started")
            self.assertIn("item", events[0])
        event_names = [event["event"] for event in received]
        self.assertEqual(event_names[0], "inbox_scan_completed")
        self.assertEqual(event_names[-1], "inbox_run_completed")
        for expected in ("inbox_item_started", "wiki_note_written", "inbox_item_completed", "wiki_synced", "context_synced"):
            self.assertIn(expected, event_names)
        # M4 context/memory were refreshed automatically after the inbox pass.
        self.assertTrue(summary["context"])
        self.assertTrue((root / "domains" / "backend-development" / "CONTEXT.md").is_file())
        self.assertTrue((root / "domains" / "backend-development" / "MEMORY.md").is_file())
        self.assertIn("Dependency Injection", (root / "domains" / "backend-development" / "CONTEXT.md").read_text(encoding="utf-8"))

        # Re-running with an empty inbox changes nothing.
        note_snapshot = {
            p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
            for p in (root / "domains").rglob("*.md")
        }
        calls.clear()
        with mock.patch.object(inbox, "_extract_item", fake_extract):
            second = inbox.process_inbox(request)
        self.assertEqual(second["processed"], 0)
        self.assertEqual(calls, [])
        note_snapshot_after = {
            p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
            for p in (root / "domains").rglob("*.md")
        }
        self.assertEqual(note_snapshot, note_snapshot_after)

        # Re-dropping identical content at the same path is skipped and archived without duplicates.
        one_path = root / "inbox" / "backend-development" / "one.png"
        one_path.write_bytes(b"img-one")
        with mock.patch.object(inbox, "_extract_item", fake_extract):
            third = inbox.process_inbox(request)
        self.assertEqual(third["processed"], 0)
        self.assertEqual(third["skipped"], 1)
        self.assertFalse(one_path.exists())
        self.assertEqual(len(list(backend_wiki.glob("*.md"))), 4)

        # Modified content is reprocessed and updates the existing note in place.
        one_path.write_bytes(b"img-one-modified")
        payloads["backend-development/one.png"] = {
            "title": "Dependency Injection",
            "summary": "Updated summary.",
            "points": ["New point"],
            "tags": ["python", "new-tag"],
            "category": "Concept",
        }
        with mock.patch.object(inbox, "_extract_item", fake_extract):
            fourth = inbox.process_inbox(request)
        self.assertEqual(fourth["processed"], 1)
        self.assertEqual(fourth["skipped"], 0)
        self.assertFalse(one_path.exists())
        self.assertEqual(len(list(backend_wiki.glob("*.md"))), 4)
        updated = parse_wiki_note(backend_wiki / "Dependency Injection.md")
        self.assertEqual(updated["summary"], "Updated summary.")
        self.assertEqual(updated["key_points"], ["Use Depends", "New point"])
        self.assertEqual(updated["tags"], ["fastapi", "python", "new-tag"])
        state_after = inbox.load_state(root / "state.json")
        self.assertNotEqual(
            {e["sha256"] for e in state_after["items"].values() if e["source_path"] == "backend-development/one.png"},
            {e["sha256"] for e in state["items"].values() if e["source_path"] == "backend-development/one.png"},
        )
        # Old archive version is preserved and the new version gets a deterministic suffix.
        processed_dir = root / "processed" / "backend-development"
        self.assertTrue((processed_dir / "one.png").is_file())
        self.assertTrue(any(p.name.startswith("one-") and p.name.endswith(".png") for p in processed_dir.iterdir()))

    def test_video_storyboard_is_bidirectional_and_has_hidden_logs(self):
        root = self._root("video-hub")
        request = self._request(root)
        inbox.init_hub(request)
        (root / "inbox" / "backend-development").mkdir(parents=True)
        (root / "inbox" / "backend-development" / "demo.mp4").write_bytes(b"video-bytes")

        def fake_video(item, req, item_root, emit, cancel_event):
            emit({"event": "run_started", "ts": "t", "kind": "video"})
            frames = item_root / "frames_src"
            frames.mkdir(parents=True, exist_ok=True)
            (frames / "frame_0000_0010s.jpg").write_bytes(b"jpeg-frame")
            trajectory = item_root / "trajectory.json"
            trajectory.write_text(json.dumps({"kind": "video_storyboard", "sources_used": ["frame"]}), encoding="utf-8")
            storyboard = {
                "video_title": "Demo Video",
                "overall_summary": "Overview.",
                "moments": [{
                    "timestamp": "00:10",
                    "seconds": 10.0,
                    "category": "Concept",
                    "title": "Dependency Injection",
                    "speech_summary": "Inject dependencies.",
                    "sub_points": ["Use Depends"],
                    "frame_file": "frame_0000_0010s.jpg",
                    "selection_rationale": "r",
                    "tags": ["fastapi"],
                }],
            }
            normalized = normalized_item_from_moment(storyboard["moments"][0], source="demo.mp4", language="en")
            return {
                "kind": "video",
                "title": storyboard["video_title"],
                "items": [normalized],
                "stem": "demo",
                "storyboard": storyboard,
                "frames_dir": str(frames),
                "trajectory_path": str(trajectory),
                "work_dir": str(item_root),
            }

        with mock.patch.object(inbox, "_extract_item", fake_video):
            summary = inbox.process_inbox(request)
        self.assertEqual(summary["processed"], 1)
        self.assertEqual(summary["failed"], 0)

        domain_dir = root / "domains" / "backend-development"
        storyboard_path = domain_dir / "storyboards" / "demo.html"
        self.assertTrue(storyboard_path.is_file())
        html_text = storyboard_path.read_text(encoding="utf-8")
        self.assertIn("assets/demo/frame_0000_0010s.jpg", html_text)
        self.assertTrue((domain_dir / "storyboards" / "assets" / "demo" / "frame_0000_0010s.jpg").is_file())
        self.assertIn('id="wiki-links"', html_text)
        self.assertIn("../wiki/Demo%20Video.md", html_text)
        self.assertIn("Demo Video", html_text)

        note_path = domain_dir / "wiki" / "Demo Video.md"
        self.assertTrue(note_path.is_file())
        self.assertEqual(list((domain_dir / "wiki").glob("*.md")), [note_path])
        note_text = note_path.read_text(encoding="utf-8")
        self.assertIn("[Open Visual Storyboard](../storyboards/demo.html)", note_text)
        self.assertIn("## Dependency Injection", note_text)
        self.assertIn("*Concept · 00:10 · #1 / 1*", note_text)
        self.assertIn("Inject dependencies.", note_text)
        self.assertIn("- Use Depends", note_text)
        note = parse_wiki_note(note_path)
        self.assertEqual(note["kind"], "storyboard_note")
        self.assertEqual(note["storyboards"], ["demo.html"])
        self.assertEqual(note["sources"], ["processed/backend-development/demo.mp4"])

        state = inbox.load_state(root / "state.json")
        entry = {e["source_path"]: e for e in state["items"].values()}["backend-development/demo.mp4"]
        self.assertEqual(entry["storyboard"], "domains/backend-development/storyboards/demo.html")
        self.assertEqual(entry["wiki_notes"], ["Demo Video"])
        self.assertTrue((root / entry["run_log"]).parent.joinpath("trajectory.json").is_file())
        self.assertTrue((root / "processed" / "backend-development" / "demo.mp4").is_file())

    def test_dry_run_no_archive_and_failure_retry(self):
        root = self._root("retry-hub")
        request = self._request(root)
        inbox.init_hub(request)
        (root / "inbox" / "backend-development").mkdir(parents=True)
        input_path = root / "inbox" / "backend-development" / "one.png"
        input_path.write_bytes(b"payload")

        calls = {"count": 0}

        def flaky_extract(item, req, item_root, emit, cancel_event):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("transient failure")
            return {
                "kind": "image",
                "title": "Retry Note",
                "items": [{"title": "Retry Note", "summary": "Works on retry.", "tags": ["retry"]}],
            }

        with mock.patch.object(inbox, "_extract_item", flaky_extract):
            failed = inbox.process_inbox(request)
        self.assertEqual(failed["failed"], 1)
        self.assertEqual(failed["processed"], 0)
        self.assertTrue(input_path.exists())
        state = inbox.load_state(root / "state.json")
        self.assertFalse(any(e.get("source_path") == "backend-development/one.png" for e in state["items"].values()))
        self.assertTrue(list((root / "domains").rglob("*.md")) == [])
        # The failed item run log is still recorded under work/_logs.
        run_logs = list((root / "work" / "_logs").rglob("run.json"))
        self.assertEqual(len(run_logs), 1)
        self.assertEqual(json.loads(run_logs[0].read_text(encoding="utf-8"))["status"], "failed")

        with mock.patch.object(inbox, "_extract_item", flaky_extract):
            retried = inbox.process_inbox(request)
        self.assertEqual(retried["processed"], 1)
        self.assertEqual(retried["failed"], 0)
        self.assertFalse(input_path.exists())
        note_path = root / "domains" / "backend-development" / "wiki" / "Retry Note.md"
        self.assertTrue(note_path.is_file())

        # Dry run plans work without extracting, archiving, or writing wiki notes.
        input_path.write_bytes(b"new-payload")
        dry_request = self._request(root, dry_run=True)
        with mock.patch.object(inbox, "_extract_item", side_effect=AssertionError("must not extract")):
            planned = inbox.process_inbox(dry_request)
        self.assertEqual(planned["planned"], 1)
        self.assertEqual(planned["processed"], 0)
        self.assertTrue(input_path.exists())

        # --no-archive keeps the raw input in inbox/ after a successful run.
        no_archive_request = self._request(root, archive=False)
        with mock.patch.object(inbox, "_extract_item", flaky_extract):
            processed = inbox.process_inbox(no_archive_request)
        self.assertEqual(processed["processed"], 1)
        self.assertEqual(processed["archived"], 0)
        self.assertTrue(input_path.exists())
        entry = {e["source_path"]: e for e in inbox.load_state(root / "state.json")["items"].values()}["backend-development/one.png"]
        self.assertIsNone(entry["processed_path"])

    def test_cancel_before_item_raises_and_leaves_inbox_untouched(self):
        root = self._root("cancel-hub")
        request = self._request(root)
        inbox.init_hub(request)
        (root / "inbox" / "backend-development").mkdir(parents=True)
        input_path = root / "inbox" / "backend-development" / "one.png"
        input_path.write_bytes(b"payload")
        cancel = threading.Event()
        cancel.set()
        events = []
        with mock.patch.object(inbox, "_extract_item", side_effect=AssertionError("must not extract")):
            with self.assertRaises(PipelineCancelled):
                inbox.process_inbox(request, emit=events.append, cancel_event=cancel)
        self.assertTrue(input_path.exists())
        self.assertEqual(events[-1]["event"], "inbox_cancelled")
        self.assertEqual(inbox.load_state(root / "state.json")["items"], {})

    def test_inbox_auto_updates_context_and_stages_recurring_skill(self):
        root = self._root("m4-hub")
        request = self._request(root)
        inbox.init_hub(request)
        (root / "inbox" / "backend-development").mkdir(parents=True)
        (root / "inbox" / "backend-development" / "one.png").write_bytes(b"one")
        (root / "inbox" / "backend-development" / "two.png").write_bytes(b"two")

        def fake_extract(item, req, item_root, emit, cancel_event):
            emit({"event": "run_started", "ts": "t", "kind": "image"})
            suffix = "One" if item["name"] == "one.png" else "Two"
            return {
                "kind": "image",
                "title": f"Deploy {suffix}",
                "items": [{
                    "category": "Instructions",
                    "title": f"Deploy {suffix}",
                    "summary": f"Deploy procedure {suffix}.",
                    "sub_points": [f"Step {suffix}"],
                    "tags": ["deployment"],
                }],
            }

        with mock.patch.object(inbox, "_extract_item", fake_extract):
            summary = inbox.process_inbox(request)
        self.assertEqual(summary["processed"], 2)
        domain_dir = root / "domains" / "backend-development"
        self.assertTrue((domain_dir / "CONTEXT.md").is_file())
        self.assertTrue((domain_dir / "MEMORY.md").is_file())
        skill_path = domain_dir / "skills" / "_staging" / "deployment" / "SKILL.md"
        self.assertTrue(skill_path.is_file())
        self.assertFalse((domain_dir / "skills" / "deployment" / "SKILL.md").exists())
        context_text = (domain_dir / "CONTEXT.md").read_text(encoding="utf-8")
        self.assertIn("## Staged Skills (Pending Human Review)", context_text)
        self.assertIn("skills/_staging/deployment/SKILL.md", context_text)
        self.assertIn("Deploy One", context_text)
        self.assertIn("Deploy Two", context_text)
        self.assertEqual(summary["context"][0]["staged_skills"], 1)
        self.assertEqual(summary["context"][0]["active_skills"], 0)

    def test_real_image_and_bundle_adapters(self):
        root = self._root("real-hub")
        request = self._request(root)
        inbox.init_hub(request)
        make_image(root / "inbox" / "backend-development" / "shot.png", 0)
        make_image(root / "inbox" / "backend-development" / "topic" / "01.png", 0)
        make_image(root / "inbox" / "backend-development" / "topic" / "02.png", 1)

        def image_payload():
            return json.dumps({
                "note_title": "Screenshot Note",
                "items": [{
                    "category": "Concept",
                    "title": "Screenshot Concept",
                    "summary": "Extracted concept.",
                    "sub_points": ["point"],
                    "tags": ["fastapi"],
                    "selection_rationale": "r",
                }],
                "trajectory": {"key_decisions": ["one item"], "uncertainties": []},
            })

        def bundle_payload():
            return json.dumps({
                "title": "Topic Bundle",
                "overall_summary": "Overview.",
                "tags": ["fastapi"],
                "items": [{
                    "category": "Concept",
                    "title": "Merged Bundle Topic",
                    "summary": "Merged takeaway.",
                    "sub_points": ["merged point"],
                    "tags": ["fastapi", "sql"],
                    "source_refs": ["01.png", "02.png"],
                    "selection_rationale": "merged",
                }],
                "trajectory": {"key_decisions": ["merged"], "uncertainties": []},
            })

        with mock.patch("pipeline.images.invoke_opencode", lambda *a, **k: image_payload()), \
             mock.patch("pipeline.bundle.invoke_opencode", lambda *a, **k: bundle_payload()):
            summary = inbox.process_inbox(request)
        self.assertEqual(summary["processed"], 2, summary)
        self.assertEqual(summary["failed"], 0, summary)
        wiki_dir = root / "domains" / "backend-development" / "wiki"
        self.assertTrue((wiki_dir / "Screenshot Concept.md").is_file())
        bundle_note_path = wiki_dir / "Merged Bundle Topic.md"
        self.assertTrue(bundle_note_path.is_file())
        bundle_note = parse_wiki_note(bundle_note_path)
        self.assertEqual(bundle_note["tags"], ["fastapi", "sql"])
        self.assertIn("sources: 01.png, 02.png", bundle_note["sources"][0])
        self.assertTrue((root / "processed" / "backend-development" / "shot.png").is_file())
        self.assertTrue((root / "processed" / "backend-development" / "topic" / "02.png").is_file())
        trajectories = list((root / "work" / "_logs").rglob("trajectory.json"))
        self.assertGreaterEqual(len(trajectories), 2)


class InboxCliTests(unittest.TestCase):
    def test_module_help_and_init(self):
        r = subprocess.run([sys.executable, "-m", "pipeline", "inbox", "--help"], capture_output=True, text=True, cwd=Path.cwd())
        self.assertEqual(r.returncode, 0)
        self.assertIn("--root", r.stdout)
        self.assertIn("--moc-min-notes", r.stdout)
        r_main = subprocess.run([sys.executable, "-m", "pipeline", "--help"], capture_output=True, text=True, cwd=Path.cwd())
        self.assertEqual(r_main.returncode, 0)
        self.assertIn("python -m pipeline inbox", r_main.stdout)

        tmp = Path(tempfile.mkdtemp(prefix="sb_test_inbox_cli_"))
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = inbox_cli.main(["--root", str(tmp), "--init", "--domain", "backend-development"])
            self.assertEqual(code, 0)
            self.assertIn("Knowledge hub ready", buf.getvalue())
            for name in ("inbox", "processed", "domains", "shared", "work"):
                self.assertTrue((tmp / name).is_dir(), name)
            self.assertTrue((tmp / "work" / "_logs").is_dir())
            self.assertIn("backend-development", (tmp / "shared" / "CONTEXT_INDEX.md").read_text(encoding="utf-8"))
            self.assertTrue((tmp / "state.json").is_file())
            self.assertEqual(json.loads((tmp / "state.json").read_text(encoding="utf-8"))["version"], 1)

            # Dry run on an empty hub is a clean no-op.
            with redirect_stdout(io.StringIO()):
                code2 = inbox_cli.main(["--root", str(tmp), "--dry-run"])
            self.assertEqual(code2, 0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
