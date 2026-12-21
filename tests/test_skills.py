import json
import shutil
import tempfile
import unittest
from pathlib import Path

from pipeline import context, skills
from pipeline.wiki import WikiStore


class SkillsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sb_test_skills_"))
        self.domains = self.tmp / "domains"
        self.store = WikiStore(self.domains)
        self.domain = "backend-development"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _add_procedural(self, domain: str, title: str, source: str, tags: list[str], points: list[str], summary: str = "Procedure."):
        return self.store.upsert_note(
            domain,
            title=title,
            summary=summary,
            category="Process/Workflow",
            key_points=points,
            tags=tags,
            sources=[source],
        )

    def _seed_deployment_pattern(self, domain: str):
        self._add_procedural(
            domain,
            "Deploy With Docker",
            "processed/backend-development/deploy.mp4",
            ["deployment", "docker"],
            ["Build image", "Run tests", "Deploy"],
            summary="Ship the service with Docker.",
        )
        self._add_procedural(
            domain,
            "Deployment Checklist",
            "processed/backend-development/checklist.png",
            ["deployment", "release"],
            ["Check migrations", "Verify health"],
            summary="Verify a release before traffic.",
        )
        self.store.upsert_note(
            domain,
            title="Docker Compose Basics",
            summary="Non-procedural concept.",
            category="Concept",
            tags=["deployment", "docker"],
            sources=["processed/backend-development/concept.png"],
        )
        self.store.sync(domain)

    def test_detect_and_stage_recurring_procedural_pattern(self):
        self._seed_deployment_pattern(self.domain)
        # Two procedural notes sharing a tag but from the same source must not qualify.
        self._add_procedural(self.domain, "Local Testing A", "processed/backend-development/same.png", ["testing"], ["Run unit tests"])
        self._add_procedural(self.domain, "Local Testing B", "processed/backend-development/same.png", ["testing"], ["Run integration tests"])
        self.store.sync(self.domain)

        result = skills.sync_skills(self.domains, self.domain)
        self.assertEqual(result["candidates"], 1)
        self.assertEqual(result["created"], 1)
        self.assertEqual(result["updated"], 0)
        self.assertEqual(result["unchanged"], 0)
        staged = result["staged"]
        self.assertEqual(len(staged), 1)
        record = staged[0]
        self.assertEqual(record["slug"], "deployment")
        self.assertEqual(record["title"], "Deployment")
        self.assertEqual(record["status"], "staged")
        self.assertEqual(record["domain"], self.domain)
        path = Path(record["path"])
        self.assertTrue(path.is_file())
        self.assertEqual(path.relative_to(self.domains).as_posix(), "backend-development/skills/_staging/deployment/SKILL.md")
        self.assertIn("processed/backend-development/deploy.mp4", record["sources"])
        self.assertIn("processed/backend-development/checklist.png", record["sources"])
        text = path.read_text(encoding="utf-8")
        self.assertIn('status: "staged"', text)
        self.assertIn("pending human review", text)
        self.assertIn("1. Build image", text)
        self.assertIn("4. Check migrations", text)
        self.assertIn("[[Deploy With Docker]]", text)
        self.assertIn("[[Deployment Checklist]]", text)
        self.assertIn("skills approve", text)
        self.assertIn("skills reject", text)

        listed = skills.list_skills(self.domains)
        self.assertEqual([(r["domain"], r["status"], r["slug"]) for r in listed], [(self.domain, "staged", "deployment")])
        # A non-procedural note is not a candidate and staged skills are not automatically active.
        self.assertFalse(skills.active_skill_path(self.domains, self.domain, "deployment").exists())

    def test_title_token_fallback_detection(self):
        domain = "ops"
        self.store.upsert_note(
            domain, title="Database Rollback Plan", summary="Rollback steps.", category="Instructions",
            key_points=["Stop writes"], tags=[], sources=["processed/ops/a.mp4"],
        )
        self.store.upsert_note(
            domain, title="Rollback Verification", summary="Verify rollback.", category="Process/Workflow",
            key_points=["Check checksums"], tags=[], sources=["processed/ops/b.png"],
        )
        self.store.sync(domain)
        result = skills.sync_skills(self.domains, domain)
        self.assertGreaterEqual(result["candidates"], 1)
        slugs = {record["slug"] for record in result["staged"]}
        self.assertIn("rollback", slugs)
        record = [r for r in skills.list_skills(self.domains, domain) if r["slug"] == "rollback"][0]
        self.assertEqual(record["status"], "staged")
        self.assertEqual(sorted(record["sources"]), ["processed/ops/a.mp4", "processed/ops/b.png"])

    def test_staging_is_idempotent_and_updates_in_place(self):
        self._seed_deployment_pattern(self.domain)
        first = skills.sync_skills(self.domains, self.domain)
        path = Path(first["staged"][0]["path"])
        initial_text = path.read_text(encoding="utf-8")
        initial_record = skills.parse_skill(path)
        self.assertIsNotNone(initial_record)

        second = skills.sync_skills(self.domains, self.domain)
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["updated"], 0)
        self.assertEqual(second["unchanged"], 1)
        self.assertEqual(path.read_text(encoding="utf-8"), initial_text)

        # Adding a third source with the same tag updates the staged skill in place.
        self._add_procedural(
            self.domain,
            "Deployment Monitoring",
            "processed/backend-development/monitor.png",
            ["deployment"],
            ["Watch error rate"],
        )
        self.store.sync(self.domain)
        third = skills.sync_skills(self.domains, self.domain)
        self.assertEqual(third["updated"], 1)
        self.assertEqual(len(third["staged"]), 1)
        self.assertEqual(Path(third["staged"][0]["path"]), path)
        updated_record = skills.parse_skill(path)
        self.assertEqual(updated_record["created_at"], initial_record["created_at"])
        self.assertIn("processed/backend-development/monitor.png", updated_record["sources"])
        self.assertIn("Deployment Monitoring", updated_record["source_notes"])
        self.assertIn("6. Watch error rate", path.read_text(encoding="utf-8"))

    def test_approve_and_reject_are_explicit_and_prevent_restaging(self):
        self._seed_deployment_pattern(self.domain)
        self._add_procedural(
            self.domain, "Debug With Logs", "processed/backend-development/debug1.mp4",
            ["debugging"], ["Read structured logs"], summary="Debug step.",
        )
        self._add_procedural(
            self.domain, "Debug Reproduction", "processed/backend-development/debug2.png",
            ["debugging"], ["Write a failing test"], summary="Reproduce bugs.",
        )
        self.store.sync(self.domain)
        staged = skills.sync_skills(self.domains, self.domain)
        slugs = {record["slug"] for record in staged["staged"]}
        self.assertEqual(slugs, {"deployment", "debugging"})

        approved = skills.promote_skill(self.domains, self.domain, "deployment")
        self.assertEqual(approved["status"], "active")
        self.assertEqual(approved["approved_by"], "human")
        self.assertTrue(approved["approved_at"])
        active_path = skills.active_skill_path(self.domains, self.domain, "deployment")
        self.assertTrue(active_path.is_file())
        self.assertFalse(skills.staged_skill_path(self.domains, self.domain, "deployment").exists())
        self.assertIn('status: "active"', active_path.read_text(encoding="utf-8"))
        self.assertNotIn("pending human review", active_path.read_text(encoding="utf-8"))

        rejected = skills.reject_skill(self.domains, self.domain, "debugging", reason="Too noisy")
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(rejected["rejection_reason"], "Too noisy")
        rejected_path = skills.rejected_skill_path(self.domains, self.domain, "debugging")
        self.assertTrue(rejected_path.is_file())
        self.assertFalse(skills.staged_skill_path(self.domains, self.domain, "debugging").exists())
        rejected_text = rejected_path.read_text(encoding="utf-8")
        self.assertIn('status: "rejected"', rejected_text)
        self.assertIn("Too noisy", rejected_text)

        statuses = {r["slug"]: r["status"] for r in skills.list_skills(self.domains, self.domain)}
        self.assertEqual(statuses, {"deployment": "active", "debugging": "rejected"})

        # Re-running detection does not restage approved or rejected skills.
        again = skills.sync_skills(self.domains, self.domain)
        self.assertEqual(again["staged"], [])
        self.assertGreaterEqual(again["skipped"], 2)
        self.assertFalse(skills.staged_skill_path(self.domains, self.domain, "deployment").exists())
        self.assertFalse(skills.staged_skill_path(self.domains, self.domain, "debugging").exists())

        with self.assertRaises(FileNotFoundError):
            skills.promote_skill(self.domains, self.domain, "missing")
        with self.assertRaises(FileExistsError):
            skills.promote_skill(self.domains, self.domain, "deployment")
        with self.assertRaises(FileNotFoundError):
            skills.reject_skill(self.domains, self.domain, "missing")

    def test_context_lists_active_and_staged_skills_after_approval(self):
        self._seed_deployment_pattern(self.domain)
        summary = context.sync_domain_context(self.domains, self.domain)
        self.assertEqual(summary["staged_skills"], 1)
        self.assertEqual(summary["active_skills"], 0)
        context_text = Path(summary["context_path"]).read_text(encoding="utf-8")
        self.assertIn("## Staged Skills (Pending Human Review)", context_text)
        self.assertIn("skills/_staging/deployment/SKILL.md", context_text)
        self.assertNotIn("## Active Skills\n\n- **Deployment**", context_text)

        skills.promote_skill(self.domains, self.domain, "deployment")
        summary2 = context.sync_domain_context(self.domains, self.domain)
        self.assertEqual(summary2["active_skills"], 1)
        self.assertEqual(summary2["staged_skills"], 0)
        context_text2 = Path(summary2["context_path"]).read_text(encoding="utf-8")
        self.assertIn("- **Deployment** (`skills/deployment/SKILL.md`)", context_text2)
        self.assertNotIn("skills/_staging/deployment/SKILL.md", context_text2)


if __name__ == "__main__":
    unittest.main()
