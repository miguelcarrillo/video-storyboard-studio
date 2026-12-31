"""Obsidian-compatible wiki store for M3 (atomic notes, wikilinks, MOCs, storyboard backlinks).

The wiki writer is deterministic and works entirely on local Markdown files so
periodic inbox runs are idempotent and testable offline. Extracted takeaways are
written as one atomic note per topic title under ``domains/<domain>/wiki/``;
existing generated notes are updated in place (union of tags, key points,
sources, and storyboards) instead of duplicated.

Wikilinks use file-basename targets (``[[Note Title]]``). Generated note files
are therefore named from their sanitized title so Obsidian resolves the links
without aliases. Storyboard links are bidirectional: wiki notes contain
``[Open Visual Storyboard](../storyboards/<file>.html)`` and companion HTML
storyboards get a ``#wiki-links`` section linking back to their notes.
"""

from __future__ import annotations

import html
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

from pipeline.render_md import render_frontmatter

WIKI_SCHEMA_VERSION = 1
WIKI_NOTE_KIND = "wiki_note"
STORYBOARD_NOTE_KIND = "storyboard_note"
MOC_NOTE_KIND = "moc"
MOC_MIN_NOTES = 5
MAX_RELATED_NOTES = 5
GENERATED_BY = "video-storyboard-studio"
MAX_TITLE_LENGTH = 120

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "your", "you",
    "are", "was", "were", "how", "what", "when", "where", "why", "not", "but",
    "can", "will", "use", "using", "used", "its", "their", "then", "than",
    "also", "more", "most", "less", "over", "under", "about", "after", "before",
    "between", "through", "while", "without", "within", "each", "every", "one",
    "two", "all", "any", "only", "via", "per", "vs", "as", "at", "by", "in",
    "is", "it", "of", "on", "or", "to", "an", "a", "be", "do", "does", "if",
}

_WINDOWS_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}

_SECTION_RE = re.compile(r"^##\s+(.+?)\s*$")
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _clean_text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _unique_strings(values: Iterable[object]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = _clean_text(value)
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def _as_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return _unique_strings(value)
    if isinstance(value, tuple):
        return _unique_strings(list(value))
    text = _clean_text(value)
    return [text] if text else []


def safe_note_title(title: str) -> str:
    """Make a title that is also a valid Obsidian file basename on Windows/macOS/Linux."""
    text = _clean_text(title)
    text = re.sub(r"[\r\n\t]+", " ", text)
    # Obsidian link syntax and Windows filename restrictions.
    text = re.sub(r'[<>:"/\\|?*#^\[\]]+', " ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if not text:
        text = "Untitled Note"
    if len(text) > MAX_TITLE_LENGTH:
        text = text[:MAX_TITLE_LENGTH].rstrip(" .")
    if text.lower() in _WINDOWS_RESERVED_NAMES or text.split(".")[0].lower() in _WINDOWS_RESERVED_NAMES:
        text = f"Note - {text}"
    return text.strip(" .")[:MAX_TITLE_LENGTH].strip(" .") or "Untitled Note"


def note_filename(title: str) -> str:
    return f"{safe_note_title(title)}.md"


def normalize_title(title: str) -> str:
    return re.sub(r"\s+", " ", _clean_text(title)).casefold()


def normalize_domain(domain: str) -> str:
    text = _clean_text(domain)
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-._").lower()
    return text or "unclassified"


def _parse_scalar(raw: str) -> Any:
    text = raw.strip()
    if text == "":
        return ""
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        pass
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [item.strip().strip("\"'") for item in inner.split(",") if item.strip()]
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        return text[1:-1]
    return text


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse a lightweight YAML frontmatter block (JSON values + basic YAML lists)."""
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, text
    end_index: int | None = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end_index = index
            break
    if end_index is None:
        return {}, text
    data: dict[str, Any] = {}
    current_list_key: str | None = None
    for raw_line in lines[1:end_index]:
        line = raw_line.rstrip("\r\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if current_list_key is not None and line.lstrip().startswith("- "):
            value = _parse_scalar(line.lstrip()[2:])
            existing = data.get(current_list_key)
            if not isinstance(existing, list):
                existing = []
            existing.append(value)
            data[current_list_key] = existing
            continue
        current_list_key = None
        if ":" not in line:
            continue
        key, raw_value = line.split(":", 1)
        key = key.strip()
        if not key:
            continue
        raw_value = raw_value.strip()
        if raw_value == "":
            data[key] = ""
            current_list_key = key
        else:
            data[key] = _parse_scalar(raw_value)
    body = "".join(lines[end_index + 1:])
    return data, body


def _parse_sections(body: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in body.splitlines():
        match = _SECTION_RE.match(line.strip())
        if match:
            current = match.group(1).strip().casefold()
            sections.setdefault(current, [])
            continue
        if current is not None:
            sections[current].append(line)
    return sections


def _bullets(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("- "):
            text = stripped[2:].strip()
            if text:
                out.append(text)
    return out


def _wikilinks(lines: list[str]) -> list[str]:
    links: list[str] = []
    for match in _WIKILINK_RE.finditer("\n".join(lines)):
        target = _clean_text(match.group(1))
        if target and target not in links:
            links.append(target)
    return links


def parse_wiki_note(path: Path) -> dict[str, Any] | None:
    """Read a wiki Markdown file into a normalized record (or None if unreadable)."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    frontmatter, body = parse_frontmatter(text)
    heading = ""
    summary_lines: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if not heading and stripped.startswith("# "):
            heading = stripped[2:].strip()
            continue
        if heading and not summary_lines and stripped and stripped.startswith("## "):
            break
        if heading and stripped and not stripped.startswith("## "):
            summary_lines.append(stripped)
        if heading and summary_lines and stripped.startswith("## "):
            break
    sections = _parse_sections(body)
    points = _bullets(sections.get("key points", []))
    if not points:
        # If an external note has no explicit Key Points section, use its summary lines as points-free.
        points = []
    related = _wikilinks(sections.get("related", []))
    title = _clean_text(frontmatter.get("title")) or heading or path.stem
    summary = _clean_text(frontmatter.get("summary"))
    if not summary:
        summary = " ".join(summary_lines).strip()
    tags = _as_list(frontmatter.get("tags"))
    sources = _as_list(frontmatter.get("sources"))
    storyboards = _as_list(frontmatter.get("storyboards"))
    kind = _clean_text(frontmatter.get("kind")) or "note"
    category = _clean_text(frontmatter.get("category")) or "Concept"
    domain = _clean_text(frontmatter.get("domain"))
    topic = _clean_text(frontmatter.get("topic"))
    generated_by = _clean_text(frontmatter.get("generated_by"))
    try:
        schema_version = int(frontmatter.get("schema_version", 0) or 0)
    except (TypeError, ValueError):
        schema_version = 0
    return {
        "title": title,
        "normalized_title": normalize_title(title),
        "path": path,
        "filename": path.name,
        "link_target": path.stem,
        "kind": kind,
        "body": body.strip(),
        "category": category,
        "summary": summary,
        "key_points": points,
        "tags": tags,
        "sources": sources,
        "storyboards": storyboards,
        "related": related,
        "domain": domain or path.parent.parent.name,
        "topic": topic,
        "generated_by": generated_by,
        "schema_version": schema_version,
        "updated_at": _clean_text(frontmatter.get("updated_at")),
        "generated": generated_by == GENERATED_BY,
    }


def _storyboard_link(storyboard: str) -> str:
    text = str(storyboard).strip()
    if text.startswith(("http://", "https://", "../")):
        return text
    cleaned = text.replace("\\", "/").lstrip("./")
    return f"../storyboards/{quote(cleaned)}"


def render_wiki_note(
    note: dict[str, Any],
    *,
    related: list[str] | None = None,
) -> str:
    """Render a generated atomic wiki note as Markdown + YAML frontmatter."""
    title = safe_note_title(str(note.get("title") or "Untitled Note"))
    summary = _clean_text(note.get("summary"))
    category = _clean_text(note.get("category")) or "Concept"
    tags = _as_list(note.get("tags"))
    sources = _as_list(note.get("sources"))
    storyboards = _as_list(note.get("storyboards"))
    points = _as_list(note.get("key_points"))
    related_targets = _unique_strings(related if related is not None else note.get("related") or [])
    related_targets = [target for target in related_targets if normalize_title(target) != normalize_title(title)]

    fields: dict[str, Any] = {
        "title": title,
        "kind": WIKI_NOTE_KIND,
        "domain": _clean_text(note.get("domain")),
        "category": category,
        "tags": tags,
        "summary": summary,
        "sources": sources,
        "storyboards": storyboards,
        "schema_version": WIKI_SCHEMA_VERSION,
        "generated_by": GENERATED_BY,
        "updated_at": _clean_text(note.get("updated_at")) or _now_iso(),
    }
    lines: list[str] = [f"# {title}", ""]
    if summary:
        lines.extend([summary, ""])
    if points:
        lines.extend(["## Key Points", ""])
        lines.extend(f"- {point}" for point in points)
        lines.append("")
    if related_targets:
        lines.extend(["## Related", ""])
        lines.extend(f"- [[{target}]]" for target in related_targets)
        lines.append("")
    if storyboards or sources:
        lines.extend(["## Sources", ""])
        for storyboard in storyboards:
            lines.append(f"- [Open Visual Storyboard]({_storyboard_link(storyboard)})")
        for source in sources:
            source_text = str(source).replace("`", "'")
            lines.append(f"- `{source_text}`")
        lines.append("")
    body = "\n".join(lines).rstrip() + "\n"
    return render_frontmatter(fields) + body


def render_storyboard_note(note: dict[str, Any], body: str) -> str:
    """Render a generated per-video storyboard note (frontmatter + card body)."""
    title = safe_note_title(str(note.get("title") or "Untitled Note"))
    fields: dict[str, Any] = {
        "title": title,
        "kind": STORYBOARD_NOTE_KIND,
        "domain": _clean_text(note.get("domain")),
        "category": _clean_text(note.get("category")) or "Concept",
        "tags": _as_list(note.get("tags")),
        "summary": _clean_text(note.get("summary")),
        "sources": _as_list(note.get("sources")),
        "storyboards": _as_list(note.get("storyboards")),
        "schema_version": WIKI_SCHEMA_VERSION,
        "generated_by": GENERATED_BY,
        "updated_at": _clean_text(note.get("updated_at")) or _now_iso(),
    }
    body_text = body.strip()
    if not body_text:
        body_text = f"# {title}"
    storyboard_links = _as_list(note.get("storyboards"))
    if storyboard_links:
        body_text = body_text.rstrip() + "\n\n## Sources\n\n" + "\n".join(
            f"- [Open Visual Storyboard]({_storyboard_link(storyboard)})"
            for storyboard in storyboard_links
        )
    return render_frontmatter(fields) + body_text.rstrip() + "\n"


def render_moc_note(
    *,
    domain: str,
    topic: str,
    notes: list[dict[str, Any]],
    updated_at: str | None = None,
) -> str:
    """Render a lightweight Map of Content index for a topic tag."""
    title = safe_note_title(f"MOC - {topic}")
    fields: dict[str, Any] = {
        "title": title,
        "kind": MOC_NOTE_KIND,
        "domain": _clean_text(domain),
        "topic": _clean_text(topic),
        "tags": _unique_strings(["moc", topic]),
        "schema_version": WIKI_SCHEMA_VERSION,
        "generated_by": GENERATED_BY,
        "updated_at": updated_at or _now_iso(),
    }
    lines = [
        f"# {title}",
        "",
        f"Map of Content for **{topic}** ({len(notes)} notes).",
        "",
    ]
    for note in sorted(notes, key=lambda item: str(item.get("title", "")).casefold()):
        target = _clean_text(note.get("link_target") or note.get("title"))
        category = _clean_text(note.get("category"))
        suffix = f" — {category}" if category else ""
        lines.append(f"- [[{target}]]{suffix}")
    lines.append("")
    body = "\n".join(lines).rstrip() + "\n"
    return render_frontmatter(fields) + body


def _title_tokens(title: str) -> set[str]:
    return {
        token for token in re.findall(r"[a-z0-9]+", title.casefold())
        if len(token) >= 3 and token not in _STOPWORDS
    }


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


class WikiStore:
    """Obsidian-compatible wiki operations rooted at ``domains_dir``."""

    def __init__(
        self,
        domains_dir: Path,
        *,
        moc_min_notes: int = MOC_MIN_NOTES,
        generated_by: str = GENERATED_BY,
    ):
        self.domains_dir = Path(domains_dir)
        self.moc_min_notes = max(1, int(moc_min_notes))
        self.generated_by = generated_by

    # ---------- paths ----------

    def domain_dir(self, domain: str) -> Path:
        return self.domains_dir / normalize_domain(domain)

    def wiki_dir(self, domain: str) -> Path:
        return self.domain_dir(domain) / "wiki"

    def storyboards_dir(self, domain: str) -> Path:
        return self.domain_dir(domain) / "storyboards"

    def ensure_domain(self, domain: str) -> tuple[Path, Path]:
        wiki_dir = self.wiki_dir(domain)
        storyboards_dir = self.storyboards_dir(domain)
        wiki_dir.mkdir(parents=True, exist_ok=True)
        storyboards_dir.mkdir(parents=True, exist_ok=True)
        return wiki_dir, storyboards_dir

    def list_domains(self) -> list[str]:
        if not self.domains_dir.is_dir():
            return []
        return sorted(
            p.name for p in self.domains_dir.iterdir()
            if p.is_dir() and not p.name.startswith(".") and (
                (p / "wiki").is_dir() or (p / "storyboards").is_dir()
            )
        )

    # ---------- reading ----------

    def list_notes(self, domain: str, *, include_mocs: bool = False) -> list[dict[str, Any]]:
        wiki_dir = self.wiki_dir(domain)
        if not wiki_dir.is_dir():
            return []
        notes: list[dict[str, Any]] = []
        for path in sorted(wiki_dir.glob("*.md"), key=lambda p: p.name.casefold()):
            record = parse_wiki_note(path)
            if record is None:
                continue
            if not include_mocs and record.get("kind") == MOC_NOTE_KIND:
                continue
            notes.append(record)
        return notes

    def list_all_notes(self, domain: str | None = None) -> list[dict[str, Any]]:
        """List all notes/MOCs for UI browsing (domain filter optional)."""
        domains = [normalize_domain(domain)] if domain else self.list_domains()
        out: list[dict[str, Any]] = []
        for name in domains:
            wiki_dir = self.wiki_dir(name)
            if not wiki_dir.is_dir():
                continue
            for path in sorted(wiki_dir.glob("*.md"), key=lambda p: p.name.casefold()):
                record = parse_wiki_note(path)
                if record is None:
                    continue
                record["domain"] = record.get("domain") or name
                out.append(record)
        return out

    def find_note_by_title(self, domain: str, title: str) -> dict[str, Any] | None:
        target = normalize_title(title)
        for note in self.list_notes(domain, include_mocs=False):
            if note.get("normalized_title") == target:
                return note
            if normalize_title(str(note.get("filename", "").removesuffix(".md"))) == target:
                return note
        return None

    # ---------- writing ----------

    def _allocate_title_and_path(self, domain: str, title: str) -> tuple[str, Path]:
        wiki_dir = self.wiki_dir(domain)
        existing_titles: set[str] = set()
        if wiki_dir.is_dir():
            for path in wiki_dir.glob("*.md"):
                existing_titles.add(normalize_title(path.stem))
                record = parse_wiki_note(path)
                if record is not None:
                    existing_titles.add(str(record.get("normalized_title") or ""))
        base = safe_note_title(title)
        candidate = base
        index = 2
        while normalize_title(candidate) in existing_titles or (wiki_dir / note_filename(candidate)).exists():
            candidate = safe_note_title(f"{base} ({index})")
            index += 1
        return candidate, wiki_dir / note_filename(candidate)

    def upsert_note(
        self,
        domain: str,
        *,
        title: str,
        summary: str = "",
        category: str = "Concept",
        key_points: Iterable[object] | None = None,
        tags: Iterable[object] | None = None,
        sources: Iterable[object] | None = None,
        storyboards: Iterable[object] | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        """Create or update an atomic note in ``domains/<domain>/wiki``.

        Existing generated notes with the same title are updated in place with a
        deterministic union of fields. If an unrelated/user-authored note owns the
        same title, a numbered title is allocated instead of overwriting it.
        """
        domain_name = normalize_domain(domain)
        self.ensure_domain(domain_name)
        new_title = safe_note_title(title)
        new_summary = _clean_text(summary)
        new_category = _clean_text(category) or "Concept"
        new_points = _unique_strings(key_points or [])
        new_tags = _unique_strings(tags or [])
        new_sources = _unique_strings(sources or [])
        new_storyboards = _unique_strings(storyboards or [])

        existing = self.find_note_by_title(domain_name, new_title)
        if existing is not None and existing.get("generated") and existing.get("kind") == WIKI_NOTE_KIND:
            note = dict(existing)
            action = "updated"
            note["title"] = existing["title"]
            if new_summary:
                note["summary"] = new_summary
            if new_category:
                note["category"] = new_category
            note["key_points"] = _unique_strings([*(existing.get("key_points") or []), *new_points])
            note["tags"] = _unique_strings([*(existing.get("tags") or []), *new_tags])
            note["sources"] = _unique_strings([*(existing.get("sources") or []), *new_sources])
            note["storyboards"] = _unique_strings([*(existing.get("storyboards") or []), *new_storyboards])
            note["domain"] = domain_name
            note["updated_at"] = updated_at or _now_iso()
            path = Path(existing["path"])
        else:
            action = "created"
            allocated_title, path = self._allocate_title_and_path(domain_name, new_title)
            note = {
                "title": allocated_title,
                "summary": new_summary,
                "category": new_category,
                "key_points": new_points,
                "tags": new_tags,
                "sources": new_sources,
                "storyboards": new_storyboards,
                "related": [],
                "domain": domain_name,
                "updated_at": updated_at or _now_iso(),
            }

        note["path"] = path
        note["filename"] = path.name
        note["link_target"] = path.stem
        note["kind"] = WIKI_NOTE_KIND
        markdown = render_wiki_note(note, related=list(note.get("related") or []))
        old_text = ""
        if path.exists():
            try:
                old_text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                old_text = ""
        changed = old_text != markdown
        if changed:
            _write_text_atomic(path, markdown)
        record = parse_wiki_note(path) or note
        record["action"] = action if changed else "unchanged"
        record["changed"] = changed
        return record

    def upsert_storyboard_note(
        self,
        domain: str,
        *,
        title: str,
        body: str,
        summary: str = "",
        category: str = "Concept",
        tags: Iterable[object] | None = None,
        sources: Iterable[object] | None = None,
        storyboards: Iterable[object] | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        """Create or update one generated note per video storyboard."""
        domain_name = normalize_domain(domain)
        self.ensure_domain(domain_name)
        new_title = safe_note_title(title)
        new_summary = _clean_text(summary)
        new_category = _clean_text(category) or "Concept"
        new_tags = _unique_strings(tags or [])
        new_sources = _unique_strings(sources or [])
        new_storyboards = _unique_strings(storyboards or [])

        existing = self.find_note_by_title(domain_name, new_title)
        if existing is not None and existing.get("generated") and existing.get("kind") == STORYBOARD_NOTE_KIND:
            note = dict(existing)
            action = "updated"
            note["title"] = existing["title"]
            if new_summary:
                note["summary"] = new_summary
            note["category"] = new_category
            note["tags"] = _unique_strings([*(existing.get("tags") or []), *new_tags])
            note["sources"] = _unique_strings([*(existing.get("sources") or []), *new_sources])
            note["storyboards"] = _unique_strings([*(existing.get("storyboards") or []), *new_storyboards])
            note["domain"] = domain_name
            note["updated_at"] = updated_at or _now_iso()
            path = Path(existing["path"])
        else:
            action = "created"
            allocated_title, path = self._allocate_title_and_path(domain_name, new_title)
            note = {
                "title": allocated_title,
                "summary": new_summary,
                "category": new_category,
                "tags": new_tags,
                "sources": new_sources,
                "storyboards": new_storyboards,
                "domain": domain_name,
                "updated_at": updated_at or _now_iso(),
            }
        note["path"] = path
        note["filename"] = path.name
        note["link_target"] = path.stem
        note["kind"] = STORYBOARD_NOTE_KIND
        markdown = render_storyboard_note(note, body)
        old_text = ""
        if path.exists():
            try:
                old_text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                old_text = ""
        changed = old_text != markdown
        if changed:
            _write_text_atomic(path, markdown)
        record = parse_wiki_note(path) or note
        record["action"] = action if changed else "unchanged"
        record["changed"] = changed
        return record

    def rebuild_links(self, domain: str) -> dict[str, Any]:
        """Recompute valid reciprocal [[wikilinks]] among notes in one domain."""
        domain_name = normalize_domain(domain)
        notes = self.list_notes(domain_name, include_mocs=False)
        if len(notes) < 2:
            # Still clear stale Related sections in generated notes if all peers vanished.
            for note in notes:
                if note.get("generated") and note.get("kind") == WIKI_NOTE_KIND and note.get("related"):
                    note["related"] = []
                    _write_text_atomic(Path(note["path"]), render_wiki_note(note, related=[]))
            return {"domain": domain_name, "updated": 0, "links": 0}

        by_target: dict[str, dict[str, Any]] = {}
        for note in notes:
            by_target[note["link_target"]] = note

        normalized_targets = {target: normalize_title(target) for target in by_target}
        tags_by_target = {
            target: {tag.casefold() for tag in _as_list(note.get("tags") or [])}
            for target, note in by_target.items()
        }
        tokens_by_target = {
            target: _title_tokens(str(note.get("title") or ""))
            for target, note in by_target.items()
        }
        # Inverted indexes: score candidates by shared tags/tokens without O(n²).
        tag_index: dict[str, list[str]] = {}
        token_index: dict[str, list[str]] = {}
        for target in by_target:
            for tag in tags_by_target[target]:
                tag_index.setdefault(tag, []).append(target)
            for token in tokens_by_target[target]:
                token_index.setdefault(token, []).append(target)

        selected: dict[str, set[str]] = {target: set() for target in by_target}
        for first_target in by_target:
            first_norm = normalized_targets[first_target]
            scores: dict[str, int] = {}
            for tag in tags_by_target[first_target]:
                for second_target in tag_index.get(tag, ()):
                    if second_target != first_target and normalized_targets[second_target] != first_norm:
                        scores[second_target] = scores.get(second_target, 0) + 3
            for token in tokens_by_target[first_target]:
                for second_target in token_index.get(token, ()):
                    if second_target != first_target and normalized_targets[second_target] != first_norm:
                        scores[second_target] = scores.get(second_target, 0) + 1
            ranked = sorted(
                ((score, target) for target, score in scores.items() if score > 0),
                key=lambda item: (-item[0], item[1].casefold()),
            )
            for _score, target in ranked[:MAX_RELATED_NOTES]:
                selected[first_target].add(target)

        # Symmetrize selected relations so generated notes link both ways.
        for source, targets in list(selected.items()):
            for target in list(targets):
                if source != target and source in by_target and target in by_target:
                    selected.setdefault(target, set()).add(source)

        updated = 0
        total_links = 0
        for note in notes:
            target = note["link_target"]
            related = sorted(
                (t for t in selected.get(target, set()) if t != target and t in by_target),
                key=str.casefold,
            )
            total_links += len(related)
            if not (note.get("generated") and note.get("kind") == WIKI_NOTE_KIND):
                continue  # Never rewrite external/user-authored notes.
            path = Path(note["path"])
            if list(note.get("related") or []) == related and path.exists():
                continue  # list_notes already parsed the current file.
            markdown = render_wiki_note(note, related=related)
            old_text = ""
            try:
                old_text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
            if markdown != old_text:
                _write_text_atomic(path, markdown)
                updated += 1
        return {"domain": domain_name, "updated": updated, "links": total_links}

    def update_mocs(self, domain: str) -> dict[str, Any]:
        """Create/update lightweight MOC notes for topic tags with >= moc_min_notes notes."""
        domain_name = normalize_domain(domain)
        self.ensure_domain(domain_name)
        records = self.list_notes(domain_name, include_mocs=False)
        atomic_notes = [
            note for note in records
            if note.get("generated") and note.get("kind") == WIKI_NOTE_KIND
        ]
        by_tag: dict[str, tuple[str, list[dict[str, Any]]]] = {}
        for note in atomic_notes:
            for tag in note.get("tags") or []:
                clean_tag = _clean_text(tag)
                if not clean_tag:
                    continue
                key = clean_tag.casefold()
                if key == "moc":
                    continue
                display, bucket = by_tag.get(key, (clean_tag, []))
                bucket.append(note)
                by_tag[key] = (display, bucket)

        created_or_updated = 0
        mocs: list[str] = []
        for key in sorted(by_tag):
            display_tag, bucket = by_tag[key]
            if len(bucket) < self.moc_min_notes:
                continue
            title = safe_note_title(f"MOC - {display_tag}")
            existing = None
            for note in self.list_notes(domain_name, include_mocs=True):
                if note.get("kind") == MOC_NOTE_KIND and normalize_title(note.get("title", "")) == normalize_title(title):
                    existing = note
                    break
            if existing is not None and not existing.get("generated"):
                continue
            path = Path(existing["path"]) if existing is not None else self.wiki_dir(domain_name) / note_filename(title)
            markdown = render_moc_note(domain=domain_name, topic=display_tag, notes=bucket)
            old_text = ""
            if path.exists():
                try:
                    old_text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    old_text = ""
            # Preserve created timestamp stability isn't critical; avoid rewrite when identical except updated_at.
            existing_body = parse_frontmatter(old_text)[1] if old_text else None
            new_body = parse_frontmatter(markdown)[1]
            if existing_body == new_body:
                mocs.append(title)
                continue
            _write_text_atomic(path, markdown)
            created_or_updated += 1
            mocs.append(title)
        return {"domain": domain_name, "mocs": mocs, "updated": created_or_updated}

    def sync(self, domain: str) -> dict[str, Any]:
        """Rebuild wikilinks and MOCs after notes were added/updated."""
        domain_name = normalize_domain(domain)
        links = self.rebuild_links(domain_name)
        mocs = self.update_mocs(domain_name)
        return {"domain": domain_name, "links": links, "mocs": mocs}

    # ---------- storyboards ----------

    def list_storyboards(self, domain: str) -> list[Path]:
        storyboards_dir = self.storyboards_dir(domain)
        if not storyboards_dir.is_dir():
            return []
        return sorted(p for p in storyboards_dir.glob("*.html") if p.is_file())


def inject_storyboard_wiki_links(html_path: Path, wiki_notes: Iterable[dict[str, Any]]) -> bool:
    """Embed/update a ``#wiki-links`` backlink section in a companion HTML storyboard."""
    path = Path(html_path)
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8", errors="replace")
    original_text = text
    # Remove any previous backlink section (idempotent re-runs).
    text = re.sub(
        r"\n?\s*<section id=\"wiki-links\".*?</section>",
        "",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    notes = [note for note in wiki_notes if note.get("filename")]
    if not notes:
        if text != original_text:
            _write_text_atomic(path, text)
            return True
        return False
    links = []
    for note in sorted(notes, key=lambda item: str(item.get("title", "")).casefold()):
        title = html.escape(str(note.get("title") or note.get("link_target") or "Note"))
        filename = quote(str(note["filename"]))
        links.append(f'<a href="../wiki/{filename}">{title}</a>')
    section = (
        '\n  <section id="wiki-links" '
        'style="max-width:1180px;margin:0 auto;padding:0 24px 32px;'
        'font-family:inherit;font-size:13px;line-height:1.6;">\n'
        '    <strong>Wiki notes:</strong> ' + " · ".join(links) + "\n"
        "  </section>"
    )
    if "</main>" in text:
        updated = text.replace("</main>", "</main>" + section, 1)
    elif "</body>" in text:
        updated = text.replace("</body>", section + "\n</body>", 1)
    else:
        updated = text + section
    if updated == original_text:
        return False
    _write_text_atomic(path, updated)
    return True


__all__ = [
    "GENERATED_BY",
    "MAX_RELATED_NOTES",
    "MOC_MIN_NOTES",
    "MOC_NOTE_KIND",
    "STORYBOARD_NOTE_KIND",
    "WIKI_NOTE_KIND",
    "WIKI_SCHEMA_VERSION",
    "WikiStore",
    "inject_storyboard_wiki_links",
    "note_filename",
    "normalize_domain",
    "normalize_title",
    "parse_frontmatter",
    "parse_wiki_note",
    "render_moc_note",
    "render_storyboard_note",
    "render_wiki_note",
    "safe_note_title",
]
