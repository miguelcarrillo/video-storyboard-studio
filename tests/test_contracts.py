import ast
import re
import unittest
from pathlib import Path

from pipeline import schema
from pipeline.events import EVENT_NAMES
from pipeline.render_md import CATEGORY_LABELS, CATEGORY_ORDER

ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = ROOT / "pipeline"
SCHEMA_PATH = PIPELINE_DIR / "SCHEMA.md"


def _section(text: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    if not match:
        raise AssertionError(f"Missing section '## {heading}' in SCHEMA.md")
    return match.group(1)


def _code_event_names() -> set[str]:
    names: set[str] = set()
    for path in sorted(PIPELINE_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            fname = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")
            if fname in ("log", "event", "build_event"):
                for kw in node.keywords:
                    if kw.arg == "event" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        names.add(kw.value.value)
                if fname in ("event", "build_event") and node.args:
                    arg = node.args[0]
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        names.add(arg.value)
    return names


class EventContractTests(unittest.TestCase):
    def test_event_catalog_matches_code(self):
        self.assertEqual(len(EVENT_NAMES), len(set(EVENT_NAMES)), "EVENT_NAMES has duplicates")
        code_names = _code_event_names()
        self.assertEqual(code_names, set(EVENT_NAMES), "pipeline event strings drift from EVENT_NAMES")

    def test_event_catalog_matches_schema_docs(self):
        body = _section(SCHEMA_PATH.read_text(encoding="utf-8"), "Event vocabulary")
        documented = re.findall(r"^\|\s*`([a-z0-9_]+)`\s*\|", body, flags=re.MULTILINE)
        self.assertEqual(len(documented), len(set(documented)), "duplicate rows in Event vocabulary table")
        self.assertEqual(set(documented), set(EVENT_NAMES), "SCHEMA.md event table drifts from EVENT_NAMES")


class CategoryContractTests(unittest.TestCase):
    def test_categories_match_schema_docs(self):
        body = _section(SCHEMA_PATH.read_text(encoding="utf-8"), "Categories")
        documented = re.findall(r"`([^`]+)`", body.split("pipeline/schema.py", 1)[0])
        self.assertEqual(documented, list(CATEGORY_ORDER))
        self.assertEqual(set(documented), set(schema.ALLOWED_CATEGORIES))
        self.assertEqual(set(CATEGORY_LABELS["en"]), set(CATEGORY_ORDER))
        self.assertEqual(set(CATEGORY_LABELS["es"]), set(CATEGORY_ORDER))


if __name__ == "__main__":
    unittest.main()
