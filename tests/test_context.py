import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from pipeline import bridges, context, context_cli, skills
from pipeline.wiki import WikiStore


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_context_"))
        self.domains = self.tmp / "domains"
        self.domain = "backend-development"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_memory_crud_aliases_and_validation(self):
        memory = context.load_memory(self.domains, self.domain)
        self.assertEqual(memory["domain"], self.domain)
        self.assertEqual(memory["baseline"], [])
        self.assertEqual(memory["experiments"], [])
        self.assertEqual(memory["ruled_out"], [])
        self.assertIsNone(memory["updated_at"])

        created = context.add_memory_entry(
            self.domains, self.domain, "validated-baseline", "Use FastAPI As API Layer",
            details="Primary API framework.", sources=["processed/a.mp4"], tags=["python"],
        )
        self.assertEqual(created["action"], "created")
        self.assertEqual(created["section"], "baseline")
        self.assertEqual(created["entry"]["title"], "Use FastAPI As API Layer")
        self.assertEqual(created["entry"]["sources"], ["processed/a.mp4"])

        unchanged = context.add_memory_entry(
            self.domains, self.domain, "baseline", "Use FastAPI As API Layer",
            details="Primary API framework.", sources=["processed/a.mp4"], tags=["python"],
        )
        self.assertEqual(unchanged["action"], "unchanged")

        updated = context.add_memory_entry(
            self.domains, self.domain, "baseline", "Use FastAPI As API Layer",
            details="Primary API framework with async routes.", sources=["processed/b.png"], tags=["fastapi"],
        )
        self.assertEqual(updated["action"], "updated")
        self.assertEqual(updated["entry"]["details"], "Primary API framework with async routes.")
        self.assertEqual(updated["entry"]["sources"], ["processed/a.mp4", "processed/b.png"])
        self.assertEqual(updated["entry"]["tags"], ["python", "fastapi"])

        exp = context.add_memory_entry(
            self.domains, self.domain, "experiments", "Trial Redis Cache",
            details="Measuring hit rate.", sources=["processed/c.png"],
        )
        self.assertEqual(exp["section"], "experiments")
        ruled = context.add_memory_entry(
            self.domains, self.domain, "ruled-out", "Reject SQLite For Prod",
            details="Lock contention.", sources=["processed/d.mp4"],
        )
        self.assertEqual(ruled["section"], "ruled_out")

        loaded = context.load_memory(self.domains, self.domain)
        self.assertEqual(len(loaded["baseline"]), 1)
        self.assertEqual(len(loaded["experiments"]), 1)
        self.assertEqual(len(loaded["ruled_out"]), 1)
        self.assertTrue((self.domains / self.domain / "memory.json").is_file())

        self.assertTrue(context.remove_memory_entry(self.domains, self.domain, "experiments", "Trial Redis Cache"))
        self.assertFalse(context.remove_memory_entry(self.domains, self.domain, "experiments", "Trial Redis Cache"))
        with self.assertRaises(ValueError):
            context.add_memory_entry(self.domains, self.domain, "nonsense", "X")
        with self.assertRaises(ValueError):
            context.add_memory_entry(self.domains, self.domain, "baseline", "  ")

    def test_sync_memory_from_wiki_and_render_memory_and_context(self):
        store = WikiStore(self.domains)
        store.upsert_note(
            self.domain, title="Install Postgres Baseline", summary="Baseline database setup.",
            category="Process/Workflow", key_points=["Run postgres container"],
            tags=["postgres", "baseline"], sources=["processed/backend-development/db.mp4"],
        )
        store.upsert_note(
            self.domain, title="Try Redis Cache", summary="Testing response cache.",
            category="Concept", tags=["redis", "experiment"],
            sources=["processed/backend-development/cache.png"],
        )
        store.upsert_note(
            self.domain, title="Use SQLite For Production", summary="Locks under load.",
            category="Pitfall", tags=["sqlite", "ruled-out"],
            sources=["processed/backend-development/sqlite.png"],
        )
        store.upsert_note(
            self.domain, title="Deploy With Docker", summary="Ship containers.",
            category="Process/Workflow", key_points=["Build", "Push", "Deploy"],
            tags=["deployment"], sources=["processed/backend-development/deploy.mp4"],
        )
        store.upsert_note(
            self.domain, title="Deployment Checklist", summary="Release verification.",
            category="Instructions", key_points=["Check migrations", "Verify health"],
            tags=["deployment"], sources=["processed/backend-development/checklist.png"],
        )
        store.sync(self.domain)
        # Add a manual baseline entry and a companion storyboard.
        context.add_memory_entry(
            self.domains, self.domain, "baseline", "Use FastAPI",
            details="Chosen web framework.", sources=["manual"],
        )
        storyboards = self.domains / self.domain / "storyboards"
        storyboards.mkdir(parents=True, exist_ok=True)
        (storyboards / "demo.html").write_text("<html></html>", encoding="utf-8")

        summary = context.sync_domain_context(self.domains, self.domain, max_context_lines=60)
        self.assertEqual(summary["context_action"], "created")
        self.assertLessEqual(summary["context_lines"], 60)
        self.assertEqual(summary["memory"]["baseline"], 2)  # manual + auto
        self.assertEqual(summary["memory"]["experiments"], 1)
        self.assertEqual(summary["memory"]["ruled_out"], 1)
        self.assertEqual(summary["staged_skills"], 1)

        memory = context.load_memory(self.domains, self.domain)
        baseline_titles = [entry["title"] for entry in memory["baseline"]]
        self.assertIn("Use FastAPI", baseline_titles)
        self.assertIn("Install Postgres Baseline", baseline_titles)
        auto_entry = [entry for entry in memory["baseline"] if entry["title"] == "Install Postgres Baseline"][0]
        self.assertTrue(auto_entry["auto"])
        self.assertTrue(any(entry["auto"] for entry in memory["experiments"]))
        self.assertTrue(any(entry["auto"] for entry in memory["ruled_out"]))

        memory_md = (self.domains / self.domain / "MEMORY.md").read_text(encoding="utf-8")
        self.assertIn('kind: "domain_memory"', memory_md)
        for heading in ("## Validated Baseline", "## Active Experiments", "## Ruled-Out Approaches"):
            self.assertIn(heading, memory_md)
        self.assertIn("Use FastAPI", memory_md)
        self.assertIn("Install Postgres Baseline", memory_md)
        self.assertIn("Try Redis Cache", memory_md)
        self.assertIn("Use SQLite For Production", memory_md)

        context_md = (self.domains / self.domain / "CONTEXT.md").read_text(encoding="utf-8")
        self.assertIn('kind: "domain_context"', context_md)
        self.assertIn("# Domain Context — backend-development", context_md)
        for heading in (
            "## Current Baseline",
            "## Active Goals & Experiments",
            "## Rules & Guardrails",
            "## Ruled-Out Approaches",
            "## Active Skills",
            "## Staged Skills (Pending Human Review)",
            "## Key Wiki Notes",
            "## Companion Storyboards",
        ):
            self.assertIn(heading, context_md)
        self.assertIn("Use FastAPI", context_md)
        self.assertIn("Install Postgres Baseline", context_md)
        self.assertIn("Try Redis Cache", context_md)
        self.assertIn("Use SQLite For Production", context_md)
        self.assertIn("[[Use SQLite For Production]]", context_md)
        self.assertIn("[[Deploy With Docker]]", context_md)
        self.assertIn("Deploy With Docker", context_md)
        self.assertIn("Deployment", context_md)
        self.assertIn("skills/_staging/deployment/SKILL.md", context_md)
        self.assertIn("[demo.html](storyboards/demo.html)", context_md)
        self.assertIn("[MEMORY.md](MEMORY.md)", context_md)
        self.assertLessEqual(len(context_md.splitlines()), 60)

        # Second sync is fully idempotent (content including timestamps is preserved).
        second = context.sync_domain_context(self.domains, self.domain, max_context_lines=60)
        self.assertEqual(second["context_action"], "unchanged")
        self.assertEqual(second["memory_action"], "unchanged")
        self.assertEqual(Path(second["context_path"]).read_text(encoding="utf-8"), context_md)
        self.assertEqual((self.domains / self.domain / "MEMORY.md").read_text(encoding="utf-8"), memory_md)
        self.assertEqual(Path(second["memory_json_path"]).read_text(encoding="utf-8"), (self.domains / self.domain / "memory.json").read_text(encoding="utf-8"))

    def test_context_line_cap_is_strict_with_large_wiki(self):
        store = WikiStore(self.domains)
        for idx in range(30):
            store.upsert_note(
                self.domain,
                title=f"Concept Note Number {idx:02d}",
                summary="A reasonably long summary for capping test. " * 4,
                category="Concept" if idx % 2 == 0 else "Pitfall",
                key_points=["point"],
                tags=["large-set", f"tag{idx % 4}"],
                sources=[f"processed/backend-development/source-{idx}.png"],
            )
        context.add_memory_entry(self.domains, self.domain, "baseline", "Baseline One", details="D" * 400)
        context.add_memory_entry(self.domains, self.domain, "experiments", "Experiment One", details="E" * 400)
        context.add_memory_entry(self.domains, self.domain, "ruled_out", "Ruled One", details="R" * 400)
        summary = context.sync_domain_context(self.domains, self.domain, max_context_lines=50)
        text = Path(summary["context_path"]).read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertLessEqual(len(lines), 50)
        self.assertIn("Domain Context — backend-development", text)
        self.assertIn("CONTEXT.md capped at 50 lines", text)
        # Default cap also stays within the roadmap's strict 250-line ceiling.
        summary_default = context.sync_domain_context(self.domains, self.domain)
        default_lines = Path(summary_default["context_path"]).read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(default_lines), context.MAX_CONTEXT_LINES)
        self.assertLessEqual(len(default_lines), 250)

    def test_sync_domains_updates_all_and_auto_memory_changes(self):
        store = WikiStore(self.domains)
        store.upsert_note("backend-development", title="FastAPI Baseline", summary="Use FastAPI.", category="Concept", tags=["baseline"], sources=["processed/a.png"])
        store.upsert_note("video-production", title="FFmpeg Cut", summary="Cut clips.", category="Instructions", tags=["video"], sources=["processed/v.mp4"])
        store.sync("backend-development")
        store.sync("video-production")
        summaries = context.sync_domains(self.domains)
        self.assertEqual([s["domain"] for s in summaries], ["backend-development", "video-production"])
        for summary in summaries:
            self.assertTrue(Path(summary["context_path"]).is_file())
            self.assertTrue(Path(summary["memory_path"]).is_file())

        # A newly tagged wiki note updates auto memory and rewrites context/memory.
        first_text = (self.domains / "backend-development" / "CONTEXT.md").read_text(encoding="utf-8")
        store.upsert_note(
            "backend-development", title="Reject MongoDB", summary="Operational overhead.", category="Concept",
            tags=["database", "ruled-out"], sources=["processed/backend-development/mongo.png"],
        )
        store.sync("backend-development")
        updated = context.sync_domain_context(self.domains, "backend-development")
        self.assertEqual(updated["memory_action"], "updated")
        self.assertEqual(updated["context_action"], "updated")
        new_text = Path(updated["context_path"]).read_text(encoding="utf-8")
        self.assertNotEqual(first_text, new_text)
        self.assertIn("Reject MongoDB", new_text)
        self.assertIn("Reject MongoDB", Path(updated["memory_path"]).read_text(encoding="utf-8"))


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_bridges_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_render_bridges_and_write_templates(self):
        for target in bridges.BRIDGE_TARGETS:
            text = bridges.render_bridge(target, domain="backend-development", hub_root="/hub")
            self.assertIn("backend-development", text)
            self.assertIn("/hub/shared/CONTEXT_INDEX.md", text)
            self.assertIn("/hub/domains/backend-development/CONTEXT.md", text)
            self.assertIn("/hub/domains/backend-development/MEMORY.md", text)
            self.assertIn("Ruled-Out Approaches", text)
            self.assertIn("Active Experiment", text)
            self.assertIn("unapproved candidates", text)
            self.assertIn("skills/_staging/", text)
        self.assertEqual(bridges.normalize_target("CLAUDE.md"), "claude")
        self.assertEqual(bridges.normalize_target("agents"), "opencode")
        with self.assertRaises(ValueError):
            bridges.normalize_target("unknown-tool")

        templates = bridges.write_bridge_templates(self.tmp / "shared")
        self.assertEqual(set(templates), {"opencode", "claude", "gemini", "generic", "readme"})
        self.assertTrue((self.tmp / "shared" / "adapters" / "AGENTS.md").is_file())
        self.assertTrue((self.tmp / "shared" / "adapters" / "CLAUDE.md").is_file())
        self.assertTrue((self.tmp / "shared" / "adapters" / "GEMINI.md").is_file())
        self.assertIn("<domain>", (self.tmp / "shared" / "adapters" / "CLAUDE.md").read_text(encoding="utf-8"))

        out = bridges.write_bridge(
            "gemini", self.tmp / "project" / "GEMINI.md",
            domain="video-production", hub_root=self.tmp,
        )
        self.assertTrue(out.is_file())
        text = out.read_text(encoding="utf-8")
        self.assertIn("video-production", text)
        self.assertIn("shared/CONTEXT_INDEX.md", text)


class ContextCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_context_cli_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_help_and_inbox_init_integration(self):
        r = subprocess.run([sys.executable, "-m", "pipeline", "context", "--help"], capture_output=True, text=True, cwd=Path.cwd())
        self.assertEqual(r.returncode, 0)
        self.assertIn("context", r.stdout.casefold())
        r_main = subprocess.run([sys.executable, "-m", "pipeline", "--help"], capture_output=True, text=True, cwd=Path.cwd())
        self.assertEqual(r_main.returncode, 0)
        self.assertIn("python -m pipeline context", r_main.stdout)

    def test_context_cli_init_memory_skills_and_bridges(self):
        domain = "backend-development"
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = context_cli.main([
                "init", "--root", str(self.tmp), "--domain", domain, "--max-context-lines", "80",
            ])
        self.assertEqual(code, 0)
        self.assertIn("Knowledge hub context ready", buf.getvalue())
        self.assertTrue((self.tmp / "shared" / "adapters" / "AGENTS.md").is_file())
        self.assertTrue((self.tmp / "shared" / "adapters" / "CLAUDE.md").is_file())
        self.assertTrue((self.tmp / "domains" / domain / "CONTEXT.md").is_file())
        self.assertIn("backend-development", (self.tmp / "shared" / "CONTEXT_INDEX.md").read_text(encoding="utf-8"))

        # Add/list/remove memory via CLI.
        with redirect_stdout(io.StringIO()):
            code = context_cli.main([
                "memory", "add", "--root", str(self.tmp),
                "--domain", domain, "--section", "baseline",
                "--title", "Use PostgreSQL", "--details", "Primary database.",
                "--source", "processed/db.mp4", "--tag", "sql",
            ])
        self.assertEqual(code, 0)
        self.assertIn("Use PostgreSQL", (self.tmp / "domains" / domain / "CONTEXT.md").read_text(encoding="utf-8"))
        self.assertIn("Use PostgreSQL", (self.tmp / "domains" / domain / "MEMORY.md").read_text(encoding="utf-8"))
        out = io.StringIO()
        with redirect_stdout(out):
            code = context_cli.main([
                "memory", "list", "--root", str(self.tmp), "--domain", domain, "--json",
            ])
        self.assertEqual(code, 0)
        memory = json.loads(out.getvalue())
        self.assertEqual(memory["baseline"][0]["title"], "Use PostgreSQL")

        # Seed wiki + recurring procedural pattern, then sync via CLI and review skills.
        store = WikiStore(self.tmp / "domains")
        for title, source in (("Deploy Service", "processed/a.mp4"), ("Deployment Checks", "processed/b.png")):
            store.upsert_note(
                domain, title=title, summary="Deploy steps.", category="Instructions",
                key_points=["Run pipeline"], tags=["deployment"], sources=[source],
            )
        store.sync(domain)
        with redirect_stdout(io.StringIO()):
            code = context_cli.main(["sync", "--root", str(self.tmp), "--domain", domain, "--max-context-lines", "80"])
        self.assertEqual(code, 0)
        self.assertIn("Staged Skills", (self.tmp / "domains" / domain / "CONTEXT.md").read_text(encoding="utf-8"))
        out = io.StringIO()
        with redirect_stdout(out):
            code = context_cli.main(["skills", "list", "--root", str(self.tmp), "--json"])
        self.assertEqual(code, 0)
        listed = json.loads(out.getvalue())
        self.assertEqual(listed[0]["slug"], "deployment")
        self.assertEqual(listed[0]["status"], "staged")

        with redirect_stdout(io.StringIO()):
            code = context_cli.main(["skills", "approve", "--root", str(self.tmp), "--domain", domain, "--slug", "deployment"])
        self.assertEqual(code, 0)
        self.assertTrue((self.tmp / "domains" / domain / "skills" / "deployment" / "SKILL.md").is_file())
        self.assertIn("Active Skills", (self.tmp / "domains" / domain / "CONTEXT.md").read_text(encoding="utf-8"))
        self.assertIn("skills/deployment/SKILL.md", (self.tmp / "domains" / domain / "CONTEXT.md").read_text(encoding="utf-8"))

        with redirect_stdout(io.StringIO()):
            code = context_cli.main([
                "memory", "remove", "--root", str(self.tmp), "--domain", domain,
                "--section", "baseline", "--entry", "Use PostgreSQL",
            ])
        self.assertEqual(code, 0)
        self.assertNotIn("Use PostgreSQL", (self.tmp / "domains" / domain / "MEMORY.md").read_text(encoding="utf-8"))

        # Concrete bridge generation + templates refresh.
        bridge_path = self.tmp / "project" / "CLAUDE.md"
        with redirect_stdout(io.StringIO()):
            code = context_cli.main([
                "bridge", "--target", "claude", "--domain", domain,
                "--root", str(self.tmp), "--output", str(bridge_path),
            ])
        self.assertEqual(code, 0)
        bridge_text = bridge_path.read_text(encoding="utf-8")
        self.assertIn(domain, bridge_text)
        self.assertIn("CONTEXT.md", bridge_text)
        self.assertIn("MEMORY.md", bridge_text)
        out = io.StringIO()
        with redirect_stdout(out):
            code = context_cli.main(["bridge", "--target", "gemini", "--domain", domain, "--root", str(self.tmp)])
        self.assertEqual(code, 0)
        self.assertIn("Gemini", out.getvalue())
        with redirect_stdout(io.StringIO()):
            code = context_cli.main(["bridges", "--root", str(self.tmp)])
        self.assertEqual(code, 0)
        self.assertTrue((self.tmp / "shared" / "adapters" / "GEMINI.md").is_file())
        with self.assertRaises(SystemExit):
            context_cli.main(["rebuild-what"])


if __name__ == "__main__":
    unittest.main()
