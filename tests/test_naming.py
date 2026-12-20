import json
import shutil
import tempfile
import unittest
from pathlib import Path

from pipeline.naming import OUTPUT_INDEX_NAME, OutputNamer, slugify_title


class SlugifyTests(unittest.TestCase):
    def test_spanish_title_slug(self):
        title = "Rol del Design Engineer: puente entre diseño y desarrollo"
        self.assertEqual(
            slugify_title(title),
            "rol-del-design-engineer-puente-entre-diseno-y-desarrollo",
        )

    def test_accents_punctuation_numbers_and_fallback(self):
        self.assertEqual(
            slugify_title("¿Qué es la caché? — Guía 2026!"),
            "que-es-la-cache-guia-2026",
        )
        self.assertEqual(slugify_title("", fallback="IMG_8126_cropped"), "img-8126-cropped")
        self.assertEqual(slugify_title(None, fallback="My Source File"), "my-source-file")
        self.assertEqual(slugify_title("!!!", fallback="source_name"), "source-name")
        self.assertEqual(slugify_title("設計", fallback="設計"), "note")
        self.assertEqual(slugify_title("設計", fallback="photo_1"), "photo-1")
        self.assertEqual(slugify_title("  Multiple   spaces / slashes  "), "multiple-spaces-slashes")
        self.assertEqual(slugify_title("Über naïve façade"), "uber-naive-facade")

    def test_length_limits(self):
        slug = slugify_title("Rol del Design Engineer: puente entre diseño y desarrollo", max_length=25)
        self.assertLessEqual(len(slug), 25)
        self.assertEqual(slug, "rol-del-design-engineer")
        self.assertFalse(slug.endswith("-"))
        self.assertEqual(slugify_title("supercalifragilistic", max_length=8), "supercal")
        self.assertEqual(slugify_title("a b c d e f", max_length=5), "a-b-c")

    def test_windows_reserved_names(self):
        self.assertEqual(slugify_title("CON"), "note-con")
        self.assertEqual(slugify_title("nul"), "note-nul")
        self.assertEqual(slugify_title("COM1"), "note-com1")
        self.assertEqual(slugify_title("console"), "console")


class OutputNamerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_naming_"))
        self.work = self.tmp / "work"
        self.output = self.tmp / "output"
        self.output.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_and_commit(self, namer, source_key, title, markdown="body\n", fallback="source"):
        filename = namer.allocate(source_key=source_key, title=title, fallback_stem=fallback)
        self.output.mkdir(parents=True, exist_ok=True)
        (self.output / filename).write_text(markdown, encoding="utf-8")
        cleanup = namer.commit(
            source_key=source_key,
            filename=filename,
            title=title,
            kind="image_note",
            markdown=markdown,
        )
        return filename, cleanup

    def test_content_slug_and_index(self):
        namer = OutputNamer(self.work, self.output)
        filename = namer.allocate(
            source_key="image:/inputs/IMG_8126_cropped.png",
            title="Rol del Design Engineer: puente entre diseño y desarrollo",
            fallback_stem="IMG_8126_cropped",
        )
        self.assertEqual(filename, "rol-del-design-engineer-puente-entre-diseno-y-desarrollo.md")
        (self.output / filename).write_text("# note\n", encoding="utf-8")
        cleanup = namer.commit(
            source_key="image:/inputs/IMG_8126_cropped.png",
            filename=filename,
            title="Rol del Design Engineer: puente entre diseño y desarrollo",
            kind="image_note",
            markdown="# note\n",
        )
        self.assertFalse(cleanup["removed_previous"])
        index = json.loads((self.work / OUTPUT_INDEX_NAME).read_text(encoding="utf-8"))
        self.assertEqual(index["version"], 1)
        entry = index["entries"]["image:/inputs/IMG_8126_cropped.png"]
        self.assertEqual(entry["filename"], filename)
        self.assertEqual(entry["kind"], "image_note")
        self.assertEqual(entry["title"], "Rol del Design Engineer: puente entre diseño y desarrollo")
        self.assertEqual(entry["output_root"], str(self.output.resolve()))
        self.assertEqual(len(entry["sha256"]), 64)

    def test_collisions_and_reruns_are_deterministic(self):
        namer = OutputNamer(self.work, self.output)
        first, _ = self._write_and_commit(namer, "image:/a.png", "Same Title", fallback="a")
        second, _ = self._write_and_commit(namer, "image:/b.png", "Same Title", fallback="b")
        self.assertEqual(first, "same-title.md")
        self.assertEqual(second, "same-title-2.md")

        # Rerunning a source keeps its own allocated filename.
        namer2 = OutputNamer(self.work, self.output)
        self.assertEqual(
            namer2.allocate(source_key="image:/b.png", title="Same Title", fallback_stem="b"),
            "same-title-2.md",
        )
        self.assertEqual(
            namer2.allocate(source_key="image:/a.png", title="Same Title", fallback_stem="a"),
            "same-title.md",
        )
        # Unknown source colliding gets the next suffix.
        self.assertEqual(
            namer2.allocate(source_key="image:/c.png", title="Same Title", fallback_stem="c"),
            "same-title-3.md",
        )

    def test_unindexed_existing_file_not_overwritten_in_content_mode(self):
        (self.output / "existing-note.md").write_text("hand written\n", encoding="utf-8")
        namer = OutputNamer(self.work, self.output)
        filename = namer.allocate(source_key="image:/x.png", title="Existing note", fallback_stem="x")
        self.assertEqual(filename, "existing-note-2.md")
        self.assertEqual((self.output / "existing-note.md").read_text(encoding="utf-8"), "hand written\n")

    def test_source_mode_preserves_legacy_behavior(self):
        (self.output / "IMG_8126_cropped.md").write_text("legacy body\n", encoding="utf-8")
        namer = OutputNamer(self.work, self.output, mode="source")
        self.assertEqual(
            namer.allocate(source_key="image:/img.png", title="Ignored Content Title", fallback_stem="IMG_8126_cropped"),
            "IMG_8126_cropped.md",
        )
        # Source mode lets the owning source overwrite its legacy file.
        (self.output / "IMG_8126_cropped.md").write_text("new body\n", encoding="utf-8")
        cleanup = namer.commit(
            source_key="image:/img.png",
            filename="IMG_8126_cropped.md",
            title="Ignored Content Title",
            kind="image_note",
            markdown="new body\n",
        )
        self.assertFalse(cleanup["removed_previous"])
        # Another source with the same fallback stem gets a suffix because index marks ownership.
        self.assertEqual(
            namer.allocate(source_key="image:/other.png", title="T", fallback_stem="IMG_8126_cropped"),
            "IMG_8126_cropped-2.md",
        )

    def test_title_change_removes_unmodified_previous_and_keeps_modified(self):
        namer = OutputNamer(self.work, self.output)
        old_name, _ = self._write_and_commit(namer, "image:/a.png", "Old Title", markdown="old body\n")
        self.assertTrue((self.output / old_name).exists())

        new_name, cleanup = self._write_and_commit(namer, "image:/a.png", "Rol del Design Engineer", markdown="new body\n")
        self.assertEqual(new_name, "rol-del-design-engineer.md")
        self.assertFalse((self.output / old_name).exists())
        self.assertTrue(cleanup["removed_previous"])
        self.assertEqual(cleanup["previous_filename"], "old-title.md")
        self.assertTrue((self.output / new_name).exists())

        # If the user edited the previous generated note, it is not deleted on rename.
        edited_name = new_name
        (self.output / edited_name).write_text("user edited\n", encoding="utf-8")
        namer2 = OutputNamer(self.work, self.output)
        next_name, cleanup2 = self._write_and_commit(namer2, "image:/a.png", "Brand New Title", markdown="fresh\n")
        self.assertEqual(next_name, "brand-new-title.md")
        self.assertTrue((self.output / edited_name).exists())
        self.assertTrue(cleanup2["kept_modified_previous"])
        self.assertFalse(cleanup2["removed_previous"])
        self.assertTrue(cleanup2["previous_filename"])

    def test_max_length_and_fallback_stem(self):
        namer = OutputNamer(self.work, self.output, max_length=20)
        self.assertEqual(
            namer.allocate(
                source_key="image:/a.png",
                title="Rol del Design Engineer: puente entre diseño y desarrollo",
                fallback_stem="a",
            ),
            "rol-del-design.md",
        )
        self.assertEqual(
            namer.allocate(source_key="image:/b.png", title="", fallback_stem="IMG_8126_cropped"),
            "img-8126-cropped.md",
        )


if __name__ == "__main__":
    unittest.main()
