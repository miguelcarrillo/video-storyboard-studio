import re
import shutil
import tempfile
import unittest
from pathlib import Path

from pipeline.wiki import (
    MOC_NOTE_KIND,
    WIKI_NOTE_KIND,
    WikiStore,
    inject_storyboard_wiki_links,
    parse_wiki_note,
    safe_note_title,
)


class WikiStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_wiki_"))
        self.domains = self.tmp / "domains"
        self.store = WikiStore(self.domains, moc_min_notes=5)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_upsert_render_and_parse_roundtrip(self):
        title = 'Pitfalls: "Don\'t" / Use [X]?'
        note = self.store.upsert_note(
            "backend-development",
            title=title,
            summary="A summary.\nSecond line.",
            category="Pitfall",
            key_points=["First point", "Second point"],
            tags=["FastAPI", "python"],
            sources=["processed/backend-development/shot.png"],
            storyboards=["demo.html"],
        )
        self.assertEqual(note["action"], "created")
        path = Path(note["path"])
        self.assertTrue(path.exists())
        self.assertEqual(path.parent.name, "wiki")
        self.assertEqual(path.stem, safe_note_title(title))
        raw_name = path.name.casefold()
        for bad in '<>:"/\\|?*#^[]':
            self.assertNotIn(bad, raw_name)

        text = path.read_text(encoding="utf-8")
        self.assertIn("# " + safe_note_title(title), text)
        self.assertIn("- First point", text)
        self.assertIn("[Open Visual Storyboard](../storyboards/demo.html)", text)
        self.assertIn("`processed/backend-development/shot.png`", text)

        parsed = parse_wiki_note(path)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["title"], safe_note_title(title))
        self.assertEqual(parsed["kind"], WIKI_NOTE_KIND)
        self.assertEqual(parsed["category"], "Pitfall")
        self.assertEqual(parsed["summary"], "A summary.\nSecond line.")
        self.assertEqual(parsed["key_points"], ["First point", "Second point"])
        self.assertEqual(parsed["tags"], ["FastAPI", "python"])
        self.assertEqual(parsed["sources"], ["processed/backend-development/shot.png"])
        self.assertEqual(parsed["storyboards"], ["demo.html"])
        self.assertTrue(parsed["generated"])

    def test_upsert_updates_generated_note_in_place_and_protects_external_note(self):
        first = self.store.upsert_note(
            "backend-development",
            title="Dependency Injection",
            summary="Old summary.",
            category="Concept",
            key_points=["Point A"],
            tags=["fastapi"],
            sources=["processed/backend-development/a.png"],
        )
        second = self.store.upsert_note(
            "backend-development",
            title="Dependency Injection",
            summary="New summary.",
            category="Instructions",
            key_points=["Point B", "Point A"],
            tags=["python", "fastapi"],
            sources=["processed/backend-development/b.png"],
            storyboards=["demo.html"],
        )
        self.assertEqual(second["action"], "updated")
        self.assertEqual(Path(second["path"]), Path(first["path"]))
        parsed = parse_wiki_note(Path(first["path"]))
        self.assertEqual(parsed["summary"], "New summary.")
        self.assertEqual(parsed["key_points"], ["Point A", "Point B"])
        self.assertEqual(parsed["tags"], ["fastapi", "python"])
        self.assertEqual(parsed["sources"], [
            "processed/backend-development/a.png",
            "processed/backend-development/b.png",
        ])
        self.assertEqual(parsed["storyboards"], ["demo.html"])
        self.assertEqual(len(list((self.domains / "backend-development" / "wiki").glob("*.md"))), 1)

        # A user-authored note with the same title is never overwritten.
        wiki_dir = self.domains / "backend-development" / "wiki"
        external_path = wiki_dir / "FastAPI Caching.md"
        external_text = "---\ntitle: FastAPI Caching\ntags: [fastapi]\n---\n\n# FastAPI Caching\n\nCustom notes.\n"
        external_path.write_text(external_text, encoding="utf-8")
        created = self.store.upsert_note(
            "backend-development",
            title="FastAPI Caching",
            summary="Generated caching note.",
            tags=["fastapi"],
        )
        self.assertEqual(created["action"], "created")
        self.assertNotEqual(Path(created["path"]), external_path)
        self.assertEqual(created["title"], "FastAPI Caching (2)")
        self.assertEqual(external_path.read_text(encoding="utf-8"), external_text)
        self.assertTrue(Path(created["path"]).name.startswith("FastAPI Caching (2)"))

    def test_wikilinks_are_reciprocal_valid_and_preserve_external_notes(self):
        self.store.upsert_note(
            "backend-development", title="FastAPI Dependency Injection", summary="DI.",
            tags=["fastapi", "python"], key_points=["Use Depends"],
        )
        self.store.upsert_note(
            "backend-development", title="FastAPI Background Tasks", summary="Tasks.",
            tags=["fastapi", "python"], key_points=["Use BackgroundTasks"],
        )
        self.store.upsert_note(
            "backend-development", title="SQL Transactions", summary="Atomicity.",
            tags=["sql"],
        )
        wiki_dir = self.domains / "backend-development" / "wiki"
        external = wiki_dir / "Postgres Indexing.md"
        external_text = "---\ntitle: Postgres Indexing\ntags: [sql]\n---\n\n# Postgres Indexing\n\nUser notes.\n"
        external.write_text(external_text, encoding="utf-8")

        result = self.store.sync("backend-development")
        self.assertGreaterEqual(result["links"]["links"], 4)
        self.assertEqual(external.read_text(encoding="utf-8"), external_text)

        notes = {n["title"]: n for n in self.store.list_notes("backend-development")}
        targets = {n["link_target"] for n in notes.values()} | {"Postgres Indexing"}
        di = notes["FastAPI Dependency Injection"]
        tasks = notes["FastAPI Background Tasks"]
        sql = notes["SQL Transactions"]
        self.assertIn("FastAPI Background Tasks", di["related"])
        self.assertIn("FastAPI Dependency Injection", tasks["related"])
        self.assertIn("Postgres Indexing", sql["related"])
        self.assertNotIn("SQL Transactions", di["related"])

        for note in notes.values():
            for related in note["related"]:
                self.assertIn(related, targets)
                self.assertNotEqual(related, note["link_target"])
            if note["generated"]:
                text = Path(note["path"]).read_text(encoding="utf-8")
                for link in re.findall(r"\[\[([^\]]+)\]\]", text):
                    self.assertIn(link, targets)
        di_text = Path(di["path"]).read_text(encoding="utf-8")
        self.assertIn("[[FastAPI Background Tasks]]", di_text)
        # Running sync again is idempotent (content unchanged, zero rewrites).
        again = self.store.sync("backend-development")
        self.assertEqual(again["links"]["updated"], 0)

    def test_moc_is_generated_at_threshold_and_idempotent(self):
        for idx in range(4):
            self.store.upsert_note(
                "backend-development",
                title=f"FastAPI Note {idx}",
                summary="Note.",
                tags=["fastapi"],
            )
        before = self.store.sync("backend-development")
        self.assertEqual(before["mocs"]["mocs"], [])
        wiki_dir = self.domains / "backend-development" / "wiki"
        self.assertFalse((wiki_dir / "MOC - fastapi.md").exists())

        self.store.upsert_note(
            "backend-development",
            title="FastAPI Note 4",
            summary="Note.",
            tags=["fastapi"],
        )
        after = self.store.sync("backend-development")
        self.assertEqual(after["mocs"]["mocs"], ["MOC - fastapi"])
        moc_path = wiki_dir / "MOC - fastapi.md"
        self.assertTrue(moc_path.exists())
        moc = parse_wiki_note(moc_path)
        self.assertEqual(moc["kind"], MOC_NOTE_KIND)
        self.assertEqual(moc["topic"], "fastapi")
        text = moc_path.read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"\[\[FastAPI Note \d\]\]", text)), 5)
        self.assertIn("Map of Content for **fastapi** (5 notes).", text)

        again = self.store.sync("backend-development")
        self.assertEqual(again["mocs"]["mocs"], ["MOC - fastapi"])
        self.assertEqual(again["mocs"]["updated"], 0)
        self.assertEqual(len(list(wiki_dir.glob("MOC - *.md"))), 1)

        # MOCs do not participate in note counts or related links.
        listed = self.store.list_notes("backend-development")
        self.assertEqual(len(listed), 5)
        self.assertTrue(all(n["kind"] == WIKI_NOTE_KIND for n in listed))

    def test_storyboard_backlink_injection_is_idempotent(self):
        note = self.store.upsert_note(
            "backend-development",
            title="Dependency Injection",
            summary="DI.",
            tags=["fastapi"],
            storyboards=["demo.html"],
        )
        storyboards_dir = self.domains / "backend-development" / "storyboards"
        storyboards_dir.mkdir(parents=True, exist_ok=True)
        html_path = storyboards_dir / "demo.html"
        html_path.write_text(
            "<!DOCTYPE html><html><body><header><h1>Demo</h1></header>"
            "<main><article>Card</article></main><script></script></body></html>",
            encoding="utf-8",
        )
        self.assertTrue(inject_storyboard_wiki_links(html_path, [note]))
        text = html_path.read_text(encoding="utf-8")
        self.assertEqual(text.count('id="wiki-links"'), 1)
        self.assertIn('../wiki/Dependency%20Injection.md', text)
        self.assertIn(">Dependency Injection</a>", text)
        # Calling again with the same notes is a no-op.
        self.assertFalse(inject_storyboard_wiki_links(html_path, [note]))
        self.assertEqual(html_path.read_text(encoding="utf-8").count('id="wiki-links"'), 1)
        # Wiki note points to the companion storyboard.
        note_text = Path(note["path"]).read_text(encoding="utf-8")
        self.assertIn("[Open Visual Storyboard](../storyboards/demo.html)", note_text)
        # Empty note list removes the generated backlink section.
        self.assertTrue(inject_storyboard_wiki_links(html_path, []))
        self.assertNotIn('id="wiki-links"', html_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
