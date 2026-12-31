import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime
from pathlib import Path

from pipeline.kb_publish import (
    KB_SOURCE,
    KbPublishRequest,
    main as kb_publish_main,
    publish_kb,
)
from pipeline.wiki import WikiStore, inject_storyboard_wiki_links, parse_frontmatter


class KbPublishTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_kb_publish_"))
        self.hub = self.tmp / "hub"
        self.domains = self.hub / "domains"
        self.kb = self.tmp / "kb"
        (self.kb / "markdown" / "03-Resources" / "auto").mkdir(parents=True)
        (self.kb / "library" / "generated" / "video-summaries").mkdir(parents=True)
        self.store = WikiStore(self.domains)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _snapshot(self, root: Path) -> dict[str, bytes]:
        return {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }

    def _request(self, **overrides) -> KbPublishRequest:
        options = {"root": self.hub, "kb_root": self.kb}
        options.update(overrides)
        return KbPublishRequest(**options)

    def _make_storyboard(self, domain: str, filename: str = "demo.html", frame_bytes: bytes = b"frame") -> Path:
        storyboards = self.domains / domain / "storyboards"
        storyboards.mkdir(parents=True, exist_ok=True)
        html_path = storyboards / filename
        html_path.write_text(
            "<!DOCTYPE html><html><body><main><h1>Demo</h1>"
            f'<img src="assets/{Path(filename).stem}/frame_0000_0010s.jpg">'
            "</main></body></html>",
            encoding="utf-8",
        )
        assets = storyboards / "assets" / Path(filename).stem
        assets.mkdir(parents=True, exist_ok=True)
        (assets / "frame_0000_0010s.jpg").write_bytes(frame_bytes)
        return html_path

    def test_publish_translates_note_into_kb_stub_and_storyboard(self):
        note = self.store.upsert_note(
            "backend-development",
            title="Dependency Injection",
            summary="DI inverts control so callers do not construct their dependencies.",
            category="Concept",
            key_points=["Pass dependencies in", "Test with doubles"],
            tags=["FastAPI", "python"],
            sources=["processed/backend-development/demo.mp4"],
            storyboards=["demo.html"],
            updated_at="2026-12-20T10:00:00",
        )
        html_path = self._make_storyboard("backend-development", "demo.html")
        inject_storyboard_wiki_links(html_path, [note])
        hub_before = self._snapshot(self.hub)

        summary = publish_kb(self._request(), now=datetime(2026, 12, 31, 9, 0, 0))

        self.assertEqual(summary["notes_created"], 1)
        self.assertEqual(summary["notes_updated"], 0)
        self.assertEqual(summary["conflicts"], [])
        self.assertEqual(summary["storyboards_copied"], 1)
        self.assertEqual(summary["assets_copied"], 1)
        # The hub is local-only and read-only during publish.
        self.assertEqual(self._snapshot(self.hub), hub_before)

        stub_path = self.kb / "markdown" / "03-Resources" / "auto" / "dependency-injection.md"
        self.assertTrue(stub_path.is_file())
        text = stub_path.read_text(encoding="utf-8")
        fields, body = parse_frontmatter(text)
        # Only KB vocabulary in the frontmatter; hub-only properties stay out.
        self.assertEqual(list(fields.keys()), ["title", "type", "tags", "created", "updated", "source"])
        for foreign in ("kind", "domain", "category", "summary", "sources", "storyboards", "schema_version", "generated_by", "updated_at"):
            self.assertNotIn(foreign, fields)
        self.assertEqual(fields["title"], "Dependency Injection")
        self.assertEqual(fields["type"], "resource")
        self.assertEqual(fields["source"], KB_SOURCE)
        self.assertEqual(fields["created"], "2026-12-31")
        self.assertEqual(fields["updated"], "2026-12-31")
        self.assertEqual(
            fields["tags"],
            ["generated", "auto", "backend-development", "fastapi", "python"],
        )
        self.assertIn("# Dependency Injection", body)
        self.assertIn("DI inverts control", body)
        self.assertIn("- source: processed/backend-development/demo.mp4", body)
        self.assertIn("- html: library/generated/video-summaries/demo.html", body)
        self.assertIn("- processed: 2026-12-20", body)
        # KB-safe scalar style: plain title/tags, not JSON-encoded strings.
        self.assertIn("\ntitle: Dependency Injection\n", text)
        self.assertIn("\ntags: [generated, auto, backend-development, fastapi, python]\n", text)

        published_html = self.kb / "library" / "generated" / "video-summaries" / "demo.html"
        self.assertTrue(published_html.is_file())
        html_text = published_html.read_text(encoding="utf-8")
        self.assertIn("assets/demo/frame_0000_0010s.jpg", html_text)
        self.assertNotIn('id="wiki-links"', html_text)
        self.assertNotIn("../wiki/", html_text)
        published_frame = self.kb / "library" / "generated" / "video-summaries" / "assets" / "demo" / "frame_0000_0010s.jpg"
        self.assertEqual(published_frame.read_bytes(), b"frame")

    def test_publish_is_idempotent_and_preserves_created_on_update(self):
        self.store.upsert_note(
            "backend-development",
            title="Dependency Injection",
            summary="Old summary.",
            tags=["fastapi"],
            sources=["processed/backend-development/demo.mp4"],
            storyboards=["demo.html"],
            updated_at="2026-12-20T10:00:00",
        )
        self._make_storyboard("backend-development", "demo.html")
        first = publish_kb(self._request(), now=datetime(2026, 12, 31, 9, 0, 0))
        self.assertEqual(first["notes_created"], 1)
        stub_path = self.kb / "markdown" / "03-Resources" / "auto" / "dependency-injection.md"
        first_text = stub_path.read_text(encoding="utf-8")
        first_mtime = stub_path.stat().st_mtime_ns

        second = publish_kb(self._request(), now=datetime(2027, 1, 1, 9, 0, 0))
        self.assertEqual(second["notes_created"], 0)
        self.assertEqual(second["notes_updated"], 0)
        self.assertEqual(second["notes_unchanged"], 1)
        self.assertEqual(second["storyboards_unchanged"], 1)
        self.assertEqual(second["assets_copied"], 0)
        self.assertEqual(stub_path.read_text(encoding="utf-8"), first_text)
        self.assertEqual(stub_path.stat().st_mtime_ns, first_mtime)

        self.store.upsert_note(
            "backend-development",
            title="Dependency Injection",
            summary="New summary.",
            tags=["fastapi"],
            sources=["processed/backend-development/demo.mp4"],
            storyboards=["demo.html"],
            updated_at="2027-01-02T10:00:00",
        )
        third = publish_kb(self._request(), now=datetime(2027, 1, 2, 9, 0, 0))
        self.assertEqual(third["notes_updated"], 1)
        fields, body = parse_frontmatter(stub_path.read_text(encoding="utf-8"))
        self.assertEqual(fields["created"], "2026-12-31")
        self.assertEqual(fields["updated"], "2027-01-02")
        self.assertIn("New summary.", body)

    def test_conflict_is_not_overwritten_unless_forced(self):
        self.store.upsert_note(
            "backend-development",
            title="Dependency Injection",
            summary="Generated summary.",
            updated_at="2026-12-20T10:00:00",
        )
        stub_path = self.kb / "markdown" / "03-Resources" / "auto" / "dependency-injection.md"
        original = "---\ntitle: My own note\ntype: note\n---\n\nHand-written.\n"
        stub_path.write_text(original, encoding="utf-8")

        blocked = publish_kb(self._request(), now=datetime(2026, 12, 31))
        self.assertEqual(len(blocked["conflicts"]), 1)
        self.assertEqual(blocked["notes_created"], 0)
        self.assertEqual(stub_path.read_text(encoding="utf-8"), original)

        forced = publish_kb(self._request(force=True), now=datetime(2026, 12, 31))
        self.assertEqual(forced["conflicts"], [])
        self.assertEqual(forced["notes_updated"], 1)
        fields, _body = parse_frontmatter(stub_path.read_text(encoding="utf-8"))
        self.assertEqual(fields["source"], KB_SOURCE)

    def test_dry_run_writes_nothing(self):
        self.store.upsert_note(
            "backend-development",
            title="Dry Run Note",
            summary="Not written.",
            storyboards=["demo.html"],
            updated_at="2026-12-20T10:00:00",
        )
        self._make_storyboard("backend-development", "demo.html")
        hub_before = self._snapshot(self.hub)
        kb_before = self._snapshot(self.kb)

        summary = publish_kb(self._request(dry_run=True), now=datetime(2026, 12, 31))
        self.assertEqual(summary["notes_created"], 1)
        self.assertEqual(summary["storyboards_copied"], 1)
        self.assertEqual(summary["assets_copied"], 1)
        self.assertEqual(self._snapshot(self.kb), kb_before)
        self.assertEqual(self._snapshot(self.hub), hub_before)

    def test_slug_collisions_get_domain_suffixes_even_with_domain_filter(self):
        self.store.upsert_note("alpha", title="Shared Title", summary="Alpha.")
        self.store.upsert_note("beta", title="Shared Title", summary="Beta.")

        summary = publish_kb(self._request(domains=["alpha"]), now=datetime(2026, 12, 31))
        self.assertEqual(summary["notes_created"], 1)
        auto_dir = self.kb / "markdown" / "03-Resources" / "auto"
        self.assertTrue((auto_dir / "shared-title-alpha.md").is_file())
        self.assertFalse((auto_dir / "shared-title.md").exists())
        self.assertFalse((auto_dir / "shared-title-beta.md").exists())

        both = publish_kb(self._request(), now=datetime(2026, 12, 31))
        self.assertEqual(both["notes_created"], 1)
        self.assertEqual(both["notes_unchanged"], 1)
        self.assertTrue((auto_dir / "shared-title-beta.md").is_file())

    def test_skips_mocs_and_non_generated_notes(self):
        for idx in range(5):
            self.store.upsert_note(
                "backend-development",
                title=f"FastAPI Note {idx}",
                summary="Note.",
                tags=["fastapi"],
            )
        sync = self.store.sync("backend-development")
        self.assertTrue(sync["mocs"]["mocs"])
        wiki_dir = self.domains / "backend-development" / "wiki"
        (wiki_dir / "User Note.md").write_text(
            "---\ntitle: User Note\ntags: [fastapi]\n---\n\n# User Note\n\nMine.\n",
            encoding="utf-8",
        )

        summary = publish_kb(self._request(), now=datetime(2026, 12, 31))
        auto_dir = self.kb / "markdown" / "03-Resources" / "auto"
        names = sorted(p.name for p in auto_dir.glob("*.md"))
        self.assertEqual(len(names), 5)
        self.assertFalse(any(name.startswith("moc-") for name in names))
        self.assertFalse((auto_dir / "user-note.md").exists())
        self.assertEqual(summary["notes_skipped"], 2)

    def test_missing_storyboard_is_reported_and_note_still_publishes(self):
        self.store.upsert_note(
            "backend-development",
            title="Image Note",
            summary="A screenshot takeaway.",
            sources=["processed/backend-development/shot.png"],
            storyboards=["missing.html"],
            updated_at="2026-12-20T10:00:00",
        )
        events = []
        summary = publish_kb(
            self._request(),
            now=datetime(2026, 12, 31),
            emit=events.append,
        )
        self.assertEqual(summary["notes_created"], 1)
        self.assertEqual(len(summary["storyboards_missing"]), 1)
        self.assertTrue(any(event["event"] == "kb_storyboard_missing" for event in events))
        stub_path = self.kb / "markdown" / "03-Resources" / "auto" / "image-note.md"
        text = stub_path.read_text(encoding="utf-8")
        self.assertIn("- source: processed/backend-development/shot.png", text)
        self.assertNotIn("- html:", text)
        self.assertNotIn("missing.html", text)

    def test_storyboard_collisions_are_renamed_with_assets(self):
        for domain, frame in (("alpha", b"alpha-frame"), ("beta", b"beta-frame")):
            note = self.store.upsert_note(
                domain,
                title=f"Note {domain}",
                summary="Summary.",
                storyboards=["demo.html"],
            )
            html_path = self._make_storyboard(domain, "demo.html", frame_bytes=frame)
            inject_storyboard_wiki_links(html_path, [note])

        summary = publish_kb(self._request(), now=datetime(2026, 12, 31))
        self.assertEqual(summary["notes_created"], 2)
        generated = self.kb / "library" / "generated" / "video-summaries"
        self.assertTrue((generated / "demo-alpha.html").is_file())
        self.assertTrue((generated / "demo-beta.html").is_file())
        self.assertFalse((generated / "demo.html").exists())
        alpha_html = (generated / "demo-alpha.html").read_text(encoding="utf-8")
        beta_html = (generated / "demo-beta.html").read_text(encoding="utf-8")
        self.assertIn("assets/demo-alpha/frame_0000_0010s.jpg", alpha_html)
        self.assertIn("assets/demo-beta/frame_0000_0010s.jpg", beta_html)
        self.assertEqual(
            (generated / "assets" / "demo-alpha" / "frame_0000_0010s.jpg").read_bytes(),
            b"alpha-frame",
        )
        self.assertEqual(
            (generated / "assets" / "demo-beta" / "frame_0000_0010s.jpg").read_bytes(),
            b"beta-frame",
        )
        alpha_stub = (self.kb / "markdown" / "03-Resources" / "auto" / "note-alpha.md").read_text(encoding="utf-8")
        self.assertIn("- html: library/generated/video-summaries/demo-alpha.html", alpha_stub)

    def _write_reindex_hook(self, *, fail: bool = False) -> None:
        scripts = self.kb / "agents" / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        marker = "reindexed.txt"
        ps_body = (
            f"$root = $env:KB_ROOT; if (-not $root) {{ exit 2 }}; "
            f"Set-Content -Path (Join-Path $root '{marker}') -Value 'ok'; "
            + ("exit 1" if fail else "exit 0")
        )
        (scripts / "reindex.ps1").write_text(ps_body + "\n", encoding="utf-8")
        sh_body = (
            "#!/usr/bin/env bash\n"
            f"printf ok > \"$KB_ROOT/{marker}\"\n"
            + ("exit 1\n" if fail else "exit 0\n")
        )
        (scripts / "reindex.sh").write_text(sh_body, encoding="utf-8")

    def test_reindex_runs_on_demand_after_changes_only(self):
        self._write_reindex_hook()
        self.store.upsert_note(
            "backend-development",
            title="Fresh Note",
            summary="Just processed.",
            updated_at="2026-12-20T10:00:00",
        )
        marker = self.kb / "reindexed.txt"

        dry = publish_kb(self._request(dry_run=True, reindex=True), now=datetime(2026, 12, 31))
        self.assertEqual(dry["reindex"]["reason"], "dry-run")
        self.assertFalse(marker.exists())

        events = []
        first = publish_kb(self._request(reindex=True), now=datetime(2026, 12, 31), emit=events.append)
        self.assertTrue(first["reindex"]["ran"])
        self.assertTrue(first["reindex"]["ok"])
        self.assertTrue(marker.is_file())
        names = [event["event"] for event in events]
        self.assertIn("kb_reindex_started", names)
        self.assertIn("kb_reindex_completed", names)

        second = publish_kb(self._request(reindex=True), now=datetime(2026, 12, 31))
        self.assertEqual(second["reindex"]["reason"], "no changes")
        self.assertFalse(second["reindex"]["ran"])

    def test_reindex_failure_is_reported_as_error(self):
        self._write_reindex_hook(fail=True)
        self.store.upsert_note(
            "backend-development",
            title="Fresh Note",
            summary="Just processed.",
            updated_at="2026-12-20T10:00:00",
        )
        events = []
        summary = publish_kb(self._request(reindex=True), now=datetime(2026, 12, 31), emit=events.append)
        self.assertEqual(summary["notes_created"], 1)
        self.assertFalse(summary["reindex"]["ok"])
        self.assertTrue(summary["errors"])
        self.assertTrue(any(event["event"] == "kb_reindex_failed" for event in events))

    def test_invalid_kb_root_is_refused(self):
        with self.assertRaises(ValueError):
            publish_kb(KbPublishRequest(root=self.hub, kb_root=self.tmp / "nowhere"))
        with self.assertRaises(ValueError):
            publish_kb(KbPublishRequest(root=self.hub, kb_root=self.hub))

    def test_helper_render_uses_kb_vocabulary(self):
        from pipeline.kb_publish import render_kb_stub

        text = render_kb_stub(
            {
                "title": "Title: with punctuation",
                "domain": "backend-development",
                "tags": ["FastAPI", "#Python", "with space"],
                "summary": "Summary.",
                "sources": [],
            },
            slug="title",
            storyboard_targets=[],
            created="2026-12-31",
            updated="2026-12-31",
            processed="2026-12-20",
        )
        fields, _body = parse_frontmatter(text)
        self.assertEqual(list(fields.keys()), ["title", "type", "tags", "created", "updated", "source"])
        self.assertEqual(fields["title"], "Title: with punctuation")
        self.assertEqual(fields["tags"], ["generated", "auto", "backend-development", "fastapi", "python", "with-space"])


class KbPublishCliTests(unittest.TestCase):
    def test_module_help(self):
        r_main = subprocess.run([sys.executable, "-m", "pipeline", "--help"], capture_output=True, text=True, cwd=Path.cwd())
        self.assertEqual(r_main.returncode, 0)
        self.assertIn("python -m pipeline kb-publish", r_main.stdout)
        r = subprocess.run([sys.executable, "-m", "pipeline", "kb-publish", "--help"], capture_output=True, text=True, cwd=Path.cwd())
        self.assertEqual(r.returncode, 0)
        self.assertIn("--kb-root", r.stdout)
        self.assertIn("--dry-run", r.stdout)
        self.assertIn("--reindex", r.stdout)

    def test_cli_dry_run_and_actual_publish(self):
        tmp = Path(tempfile.mkdtemp(prefix="sb_test_kb_publish_cli_"))
        try:
            hub = tmp / "hub"
            kb = tmp / "kb"
            domains = hub / "domains"
            (kb / "markdown" / "03-Resources" / "auto").mkdir(parents=True)
            (kb / "library" / "generated" / "video-summaries").mkdir(parents=True)
            WikiStore(domains).upsert_note("backend-development", title="CLI Note", summary="From CLI.", updated_at="2026-12-20T10:00:00")

            buf = io.StringIO()
            from contextlib import redirect_stdout

            with redirect_stdout(buf):
                code = kb_publish_main(["--root", str(hub), "--kb-root", str(kb), "--dry-run"])
            self.assertEqual(code, 0)
            self.assertIn("dry-run", buf.getvalue().lower())
            stub = kb / "markdown" / "03-Resources" / "auto" / "cli-note.md"
            self.assertFalse(stub.exists())

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                code2 = kb_publish_main(["--root", str(hub), "--kb-root", str(kb)])
            self.assertEqual(code2, 0)
            self.assertTrue(stub.is_file())

            # JSONL mode emits structured events.
            r = subprocess.run(
                [sys.executable, "-m", "pipeline", "kb-publish", "--root", str(hub), "--kb-root", str(kb), "--events-jsonl"],
                capture_output=True,
                text=True,
                cwd=Path.cwd(),
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            events = [json.loads(line) for line in r.stdout.splitlines() if line.strip()]
            names = [event["event"] for event in events]
            self.assertIn("kb_publish_started", names)
            self.assertIn("kb_publish_completed", names)
            self.assertIn("kb_note_unchanged", names)

            err = io.StringIO()
            with redirect_stderr(err):
                code_bad = kb_publish_main(["--root", str(hub), "--kb-root", str(tmp / "missing")])
            self.assertEqual(code_bad, 1)
            self.assertIn("KB root", err.getvalue())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
