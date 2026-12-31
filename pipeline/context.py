"""M4 domain context and tiered memory for safe cross-tool AI grounding.

Each domain gets two generated, human-readable files plus structured state:

- ``domains/<domain>/CONTEXT.md`` — strictly line-capped hot entrypoint
  (default <= 240 lines) with baseline, active experiments, guardrails,
  ruled-out approaches, active/staged skills, key wiki notes and storyboard
  pointers.
- ``domains/<domain>/MEMORY.md`` — readable mirror of the three memory tiers:
  **Validated Baseline**, **Active Experiments**, **Ruled-Out Approaches**.
- ``domains/<domain>/memory.json`` — canonical structured memory entries
  (manual or tag-derived from wiki notes). `MEMORY.md` and `CONTEXT.md` are
  regenerated from it plus the wiki/skills state.

Rendering is idempotent: unchanged content keeps its existing ``updated_at``
timestamp and is not rewritten.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

from pipeline.naming import slugify_title
from pipeline.render_md import render_frontmatter
from pipeline.skills import list_skills, sync_skills
from pipeline.wiki import GENERATED_BY, WikiStore, normalize_domain, normalize_title, parse_frontmatter

CONTEXT_SCHEMA_VERSION = 1
MEMORY_SCHEMA_VERSION = 1
DEFAULT_MAX_CONTEXT_LINES = 240
MAX_CONTEXT_LINES = 250
CONTEXT_FILENAME = "CONTEXT.md"
MEMORY_MD_FILENAME = "MEMORY.md"
MEMORY_JSON_FILENAME = "memory.json"
MEMORY_SECTIONS = ("baseline", "experiments", "ruled_out")
MEMORY_SECTION_ALIASES = {
    "baseline": "baseline",
    "validated": "baseline",
    "validated_baseline": "baseline",
    "validated-baseline": "baseline",
    "experiments": "experiments",
    "experiment": "experiments",
    "active_experiments": "experiments",
    "active-experiments": "experiments",
    "ruled_out": "ruled_out",
    "ruled-out": "ruled_out",
    "ruledout": "ruled_out",
    "rejected": "ruled_out",
}
MEMORY_SECTION_TITLES = {
    "baseline": "Validated Baseline",
    "experiments": "Active Experiments",
    "ruled_out": "Ruled-Out Approaches",
}

BASELINE_TAGS = ("baseline", "validated", "standard", "decision", "stack", "architecture", "best-practice", "recommended", "adopt")
EXPERIMENT_TAGS = ("experiment", "experimental", "active-experiment", "poc", "prototype", "trial", "spike")
RULED_OUT_TAGS = ("ruled-out", "rejected", "avoid", "anti-pattern", "deprecated", "do-not-use")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _clean_text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _as_list(value: object) -> list[str]:
    if value is None:
        return []
    entries = list(value) if isinstance(value, (list, tuple)) else [value]
    out: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        text = _clean_text(entry)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            out.append(text)
    return out


def normalize_memory_section(section: str) -> str:
    key = _clean_text(section).casefold().replace(" ", "_")
    if key in MEMORY_SECTION_ALIASES:
        return MEMORY_SECTION_ALIASES[key]
    raise ValueError(
        f"Unknown memory section {section!r}; expected one of: "
        "baseline, experiments, ruled_out"
    )


def domain_dir(domains_dir: Path, domain: str) -> Path:
    return Path(domains_dir) / normalize_domain(domain)


def context_path(domains_dir: Path, domain: str) -> Path:
    return domain_dir(domains_dir, domain) / CONTEXT_FILENAME


def memory_md_path(domains_dir: Path, domain: str) -> Path:
    return domain_dir(domains_dir, domain) / MEMORY_MD_FILENAME


def memory_json_path(domains_dir: Path, domain: str) -> Path:
    return domain_dir(domains_dir, domain) / MEMORY_JSON_FILENAME


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------------------
# Memory store (memory.json)
# ---------------------------------------------------------------------------


def empty_memory(domain: str) -> dict[str, Any]:
    return {
        "version": MEMORY_SCHEMA_VERSION,
        "domain": normalize_domain(domain),
        "updated_at": None,
        "baseline": [],
        "experiments": [],
        "ruled_out": [],
    }


def _clean_entry(raw: dict[str, Any], section: str) -> dict[str, Any] | None:
    title = _clean_text(raw.get("title"))
    if not title:
        return None
    entry_id = _clean_text(raw.get("id")) or slugify_title(title, fallback="memory", max_length=60)
    return {
        "id": entry_id,
        "title": title,
        "details": _clean_text(raw.get("details", raw.get("summary", ""))),
        "sources": _as_list(raw.get("sources") or []),
        "tags": _as_list(raw.get("tags") or []),
        "auto": bool(raw.get("auto", False)),
        "created_at": _clean_text(raw.get("created_at")) or _now_iso(),
        "updated_at": _clean_text(raw.get("updated_at")) or _clean_text(raw.get("created_at")) or _now_iso(),
    }


def load_memory(domains_dir: Path, domain: str) -> dict[str, Any]:
    domain_name = normalize_domain(domain)
    path = memory_json_path(domains_dir, domain_name)
    data: dict[str, Any] = {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(parsed, dict):
            data = parsed
    except (OSError, json.JSONDecodeError):
        data = {}
    memory = empty_memory(domain_name)
    memory["updated_at"] = _clean_text(data.get("updated_at")) or None
    for section in MEMORY_SECTIONS:
        raw_entries = data.get(section)
        if not isinstance(raw_entries, list):
            continue
        cleaned: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in raw_entries:
            if not isinstance(raw, dict):
                continue
            entry = _clean_entry(raw, section)
            if entry is None:
                continue
            key = entry["id"].casefold()
            if key in seen:
                continue
            seen.add(key)
            cleaned.append(entry)
        memory[section] = cleaned
    return memory


def _memory_signature(memory: dict[str, Any]) -> str:
    payload = {
        "version": MEMORY_SCHEMA_VERSION,
        "domain": normalize_domain(str(memory.get("domain") or "unclassified")),
        **{section: memory.get(section, []) for section in MEMORY_SECTIONS},
    }
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def save_memory(domains_dir: Path, domain: str, memory: dict[str, Any], *, touch: bool = True) -> bool:
    """Persist memory.json; returns False when structured content is unchanged."""
    domain_name = normalize_domain(domain)
    memory["version"] = MEMORY_SCHEMA_VERSION
    memory["domain"] = domain_name
    existing = load_memory(domains_dir, domain_name)
    unchanged = _memory_signature(existing) == _memory_signature(memory) and bool(existing.get("updated_at"))
    if unchanged:
        return False
    memory["updated_at"] = _now_iso() if touch else (memory.get("updated_at") or _now_iso())
    path = memory_json_path(domains_dir, domain_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(memory, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return True


def _find_entry(memory: dict[str, Any], section: str, *, entry_id: str | None = None, title: str | None = None) -> tuple[int | None, dict[str, Any] | None]:
    entries: list[dict[str, Any]] = memory.setdefault(section, [])
    norm_id = _clean_text(entry_id).casefold() if entry_id else ""
    norm_title = normalize_title(title or "")
    for index, entry in enumerate(entries):
        if norm_id and str(entry.get("id") or "").casefold() == norm_id:
            return index, entry
        if norm_title and normalize_title(str(entry.get("title") or "")) == norm_title:
            return index, entry
    return None, None


def _unique_entry_id(memory: dict[str, Any], section: str, title: str, preferred: str | None = None) -> str:
    base = _clean_text(preferred) or slugify_title(title, fallback="memory", max_length=60)
    taken = {
        str(entry.get("id") or "").casefold()
        for name in MEMORY_SECTIONS
        for entry in memory.get(name, [])
    }
    candidate = base
    index = 2
    while candidate.casefold() in taken:
        candidate = f"{base}-{index}"
        index += 1
    return candidate


def _upsert_memory_entry(
    memory: dict[str, Any],
    domain_name: str,
    section_name: str,
    title: str,
    *,
    details: str = "",
    sources: Iterable[object] | None = None,
    tags: Iterable[object] | None = None,
    auto: bool = False,
    entry_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Apply one create/update to an in-memory store; returns (action, entry)."""
    clean_title = _clean_text(title)
    if not clean_title:
        raise ValueError("Memory entry requires a non-empty title.")
    index, existing = _find_entry(memory, section_name, entry_id=entry_id, title=clean_title)
    now = _now_iso()
    if existing is not None:
        updated = dict(existing)
        if _clean_text(details):
            updated["details"] = _clean_text(details)
        updated["sources"] = _as_list([*(existing.get("sources") or []), *_as_list(sources or [])])
        updated["tags"] = _as_list([*(existing.get("tags") or []), *_as_list(tags or [])])
        if auto:
            updated["auto"] = True
        comparison_old = {k: v for k, v in existing.items() if k != "updated_at"}
        comparison_new = {k: v for k, v in updated.items() if k != "updated_at"}
        if comparison_old == comparison_new:
            return "unchanged", existing
        updated["updated_at"] = now
        assert index is not None
        memory[section_name][index] = updated
        return "updated", updated

    entry = {
        "id": _unique_entry_id(memory, section_name, clean_title, entry_id),
        "title": clean_title,
        "details": _clean_text(details),
        "sources": _as_list(sources or []),
        "tags": _as_list(tags or []),
        "auto": bool(auto),
        "created_at": now,
        "updated_at": now,
    }
    memory.setdefault(section_name, []).append(entry)
    return "created", entry


def add_memory_entry(
    domains_dir: Path,
    domain: str,
    section: str,
    title: str,
    *,
    details: str = "",
    sources: Iterable[object] | None = None,
    tags: Iterable[object] | None = None,
    auto: bool = False,
    entry_id: str | None = None,
) -> dict[str, Any]:
    """Create or update one structured memory entry and persist memory.json."""
    domain_name = normalize_domain(domain)
    section_name = normalize_memory_section(section)
    memory = load_memory(domains_dir, domain_name)
    memory.setdefault("domain", domain_name)
    action, entry = _upsert_memory_entry(
        memory, domain_name, section_name, title,
        details=details, sources=sources, tags=tags, auto=auto, entry_id=entry_id,
    )
    if action in ("created", "updated"):
        save_memory(domains_dir, domain_name, memory)
    return {"domain": domain_name, "section": section_name, "entry": entry, "action": action}


def remove_memory_entry(domains_dir: Path, domain: str, section: str, entry_ref: str) -> bool:
    """Remove a memory entry by id or title; returns True when removed."""
    domain_name = normalize_domain(domain)
    section_name = normalize_memory_section(section)
    memory = load_memory(domains_dir, domain_name)
    index, existing = _find_entry(memory, section_name, entry_id=entry_ref, title=entry_ref)
    if existing is None or index is None:
        return False
    del memory[section_name][index]
    save_memory(domains_dir, domain_name, memory)
    return True


def _has_section_tag(tags: Iterable[str], keywords: tuple[str, ...]) -> bool:
    normalized = {re.sub(r"[_\s]+", "-", _clean_text(tag).casefold()) for tag in tags if _clean_text(tag)}
    for tag in normalized:
        for keyword in keywords:
            if tag == keyword or tag.startswith(keyword + "-") or tag.endswith("-" + keyword):
                return True
    return False


def _section_from_note_tags(tags: Iterable[str]) -> str | None:
    tags = list(tags)
    if _has_section_tag(tags, RULED_OUT_TAGS):
        return "ruled_out"
    if _has_section_tag(tags, EXPERIMENT_TAGS):
        return "experiments"
    if _has_section_tag(tags, BASELINE_TAGS):
        return "baseline"
    return None


def sync_memory_from_wiki(
    domains_dir: Path,
    domain: str,
    *,
    wiki_notes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Add/update auto memory entries from wiki notes carrying memory-ish tags."""
    domain_name = normalize_domain(domain)
    if wiki_notes is None:
        wiki_notes = WikiStore(domains_dir).list_notes(domain_name, include_mocs=False)
    memory = load_memory(domains_dir, domain_name)
    memory.setdefault("domain", domain_name)
    added = updated = unchanged = 0
    changed = False
    for note in wiki_notes:
        if not isinstance(note, dict):
            continue
        title = _clean_text(note.get("title"))
        if not title:
            continue
        tags = _as_list(note.get("tags") or [])
        section = _section_from_note_tags(tags)
        if section is None:
            continue
        entry_id = "wiki-" + slugify_title(title, fallback="note", max_length=60)
        # Move an auto entry if its source note changed memory section.
        for other_section in MEMORY_SECTIONS:
            if other_section == section:
                continue
            idx, existing = _find_entry(memory, other_section, entry_id=entry_id)
            if existing is not None and existing.get("auto") and idx is not None:
                del memory[other_section][idx]
                changed = True
        action, _entry = _upsert_memory_entry(
            memory,
            domain_name,
            section,
            title,
            details=_clean_text(note.get("summary")),
            sources=_as_list(note.get("sources") or []),
            tags=tags,
            auto=True,
            entry_id=entry_id,
        )
        if action == "created":
            added += 1
            changed = True
        elif action == "updated":
            updated += 1
            changed = True
        else:
            unchanged += 1
    if changed:
        save_memory(domains_dir, domain_name, memory)
    return {
        "domain": domain_name,
        "added": added,
        "updated": updated,
        "unchanged": unchanged,
        "memory": memory,
    }


# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------


def _truncate(text: str, limit: int = 240) -> str:
    value = _clean_text(text).replace("\n", " ")
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 3)].rstrip() + "..."


def _render_memory_entry(entry: dict[str, Any]) -> list[str]:
    title = _clean_text(entry.get("title"))
    details = _truncate(str(entry.get("details") or ""), 320)
    auto_suffix = " *(auto)*" if entry.get("auto") else ""
    line = f"- **{title}**{auto_suffix}"
    if details:
        line += f" — {details}"
    lines = [line]
    meta: list[str] = []
    if entry.get("sources"):
        meta.append("sources: " + ", ".join(f"`{_truncate(str(s), 80)}`" for s in (entry.get("sources") or [])[:4]))
    if entry.get("tags"):
        meta.append("tags: " + ", ".join(str(tag) for tag in (entry.get("tags") or [])[:8]))
    if meta:
        lines.append("  - " + "; ".join(meta))
    return lines


def render_memory_markdown(memory: dict[str, Any], domain: str, *, updated_at: str | None = None) -> str:
    domain_name = normalize_domain(domain)
    fields: dict[str, Any] = {
        "title": f"Memory — {domain_name}",
        "kind": "domain_memory",
        "domain": domain_name,
        "schema_version": MEMORY_SCHEMA_VERSION,
        "generated_by": GENERATED_BY,
        "updated_at": updated_at or memory.get("updated_at") or _now_iso(),
    }
    lines: list[str] = [
        f"# Memory — {domain_name}",
        "",
        "Human-readable mirror of `memory.json`. Separate validated decisions from active experiments and ruled-out approaches so external agents do not re-propose things you already rejected.",
        "",
    ]
    for section in MEMORY_SECTIONS:
        entries = memory.get(section) or []
        lines.extend([f"## {MEMORY_SECTION_TITLES[section]}", ""])
        if entries:
            for entry in entries:
                lines.extend(_render_memory_entry(entry))
        else:
            lines.append("_None recorded yet._")
        lines.append("")
    body = "\n".join(lines).rstrip() + "\n"
    return render_frontmatter(fields) + body


def _render_context_memory_section(entries: list[dict[str, Any]], limit: int = 8) -> list[str]:
    if not entries:
        return ["_None recorded yet._"]
    lines: list[str] = []
    for entry in entries[:limit]:
        title = _clean_text(entry.get("title"))
        details = _truncate(str(entry.get("details") or ""), 220)
        suffix = f" — {details}" if details else ""
        lines.append(f"- **{title}**{suffix}")
    if len(entries) > limit:
        lines.append(f"- _...and {len(entries) - limit} more in MEMORY.md_")
    return lines


def _select_key_notes(notes: list[dict[str, Any]], limit: int = 15) -> list[dict[str, Any]]:
    def score(note: dict[str, Any]) -> int:
        category = _clean_text(note.get("category"))
        value = len(note.get("tags") or []) + len(note.get("related") or []) * 2
        if category in ("Concept", "Definition", "Process/Workflow", "Instructions"):
            value += 2
        if category == "Pitfall":
            value += 2
        if category == "Comparison":
            value += 1
        return value

    ordered = sorted(
        notes,
        key=lambda note: (-score(note), _clean_text(note.get("title")).casefold()),
    )
    return ordered[:limit]


def render_context_markdown(
    domain: str,
    *,
    memory: dict[str, Any],
    wiki_notes: list[dict[str, Any]],
    active_skills: list[dict[str, Any]],
    staged_skills: list[dict[str, Any]],
    storyboards: list[Path],
    max_lines: int = DEFAULT_MAX_CONTEXT_LINES,
    updated_at: str | None = None,
) -> str:
    domain_name = normalize_domain(domain)
    cap = max(20, min(MAX_CONTEXT_LINES, int(max_lines)))
    fields: dict[str, Any] = {
        "title": f"Domain Context — {domain_name}",
        "kind": "domain_context",
        "domain": domain_name,
        "schema_version": CONTEXT_SCHEMA_VERSION,
        "generated_by": GENERATED_BY,
        "updated_at": updated_at or _now_iso(),
    }
    lines: list[str] = [
        f"# Domain Context — {domain_name}",
        "",
        f"> Hot entrypoint for AI assistants working in this domain. Read this file first, then follow linked wiki notes. Keep it concise (capped at {cap} lines); deeper detail lives in `wiki/`, `MEMORY.md`, and `skills/`.",
        "",
        "## Current Baseline",
        "",
        *_render_context_memory_section(memory.get("baseline") or []),
        "",
        "## Active Goals & Experiments",
        "",
        *_render_context_memory_section(memory.get("experiments") or []),
        "",
        "## Rules & Guardrails",
        "",
    ]
    pitfalls = [
        note for note in wiki_notes
        if _clean_text(note.get("category")) == "Pitfall"
    ]
    pitfalls.sort(key=lambda note: _clean_text(note.get("title")).casefold())
    if pitfalls:
        for note in pitfalls[:8]:
            target = _clean_text(note.get("link_target")) or _clean_text(note.get("title"))
            summary = _truncate(str(note.get("summary") or ""), 170)
            lines.append(f"- [[{target}]] — {summary}" if summary else f"- [[{target}]]")
        if len(pitfalls) > 8:
            lines.append(f"- _...and {len(pitfalls) - 8} more in `wiki/`_")
    else:
        lines.append("_No pitfall notes recorded yet._")
    lines.extend([
        "",
        "## Ruled-Out Approaches",
        "",
        *_render_context_memory_section(memory.get("ruled_out") or []),
        "",
        "## Active Skills",
        "",
    ])
    if active_skills:
        for skill in active_skills[:6]:
            desc = _truncate(str(skill.get("description") or ""), 160)
            rel = f"skills/{skill.get('slug')}/SKILL.md"
            lines.append(f"- **{skill.get('title')}** (`{rel}`)" + (f" — {desc}" if desc else ""))
        if len(active_skills) > 6:
            lines.append(f"- _...and {len(active_skills) - 6} more in `skills/`_")
    else:
        lines.append("_None active yet._")
    if staged_skills:
        lines.extend(["", "## Staged Skills (Pending Human Review)", ""])
        for skill in staged_skills[:6]:
            rel = f"skills/_staging/{skill.get('slug')}/SKILL.md"
            lines.append(f"- **{skill.get('title')}** (`{rel}`) — staged only; not active until approved")
        if len(staged_skills) > 6:
            lines.append(f"- _...and {len(staged_skills) - 6} more awaiting review_")
    lines.extend(["", "## Key Wiki Notes", ""])
    key_notes = _select_key_notes(wiki_notes)
    if key_notes:
        for note in key_notes:
            target = _clean_text(note.get("link_target")) or _clean_text(note.get("title"))
            category = _clean_text(note.get("category")) or "Concept"
            summary = _truncate(str(note.get("summary") or ""), 150)
            tags = ", ".join(str(tag) for tag in (note.get("tags") or [])[:5])
            meta = f"*{category}*" + (f"; tags: {tags}" if tags else "")
            lines.append(f"- [[{target}]] — {meta}" + (f" — {summary}" if summary else ""))
        if len(wiki_notes) > len(key_notes):
            lines.append(f"- _...and {len(wiki_notes) - len(key_notes)} more in `wiki/`_")
    else:
        lines.append("_No wiki notes yet._")
    lines.extend(["", "## Companion Storyboards", ""])
    if storyboards:
        for path in storyboards[:10]:
            name = Path(path).name
            lines.append(f"- [{name}](storyboards/{quote(name)})")
        if len(storyboards) > 10:
            lines.append(f"- _...and {len(storyboards) - 10} more in `storyboards/`_")
    else:
        lines.append("_None yet._")
    lines.extend([
        "",
        "## Related Files",
        "",
        "- Memory tiers: [MEMORY.md](MEMORY.md) (structured source: `memory.json`)",
        "- Atomic wiki notes + MOCs: `wiki/`",
        "- Active skills: `skills/` · staged (unapproved): `skills/_staging/`",
        "- Visual storyboards: `storyboards/`",
        "",
    ])
    body = "\n".join(lines).rstrip() + "\n"
    text = render_frontmatter(fields) + body
    all_lines = text.splitlines()
    if len(all_lines) > cap:
        # Keep a syntactically valid frontmatter block when possible.
        trimmed = all_lines[: cap - 1]
        text = "\n".join(trimmed) + f"\n... (CONTEXT.md capped at {cap} lines; see wiki/, MEMORY.md, skills/ for full detail)\n"
    return text


# ---------------------------------------------------------------------------
# Sync / generated files
# ---------------------------------------------------------------------------


def _existing_updated_at(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    frontmatter, _body = parse_frontmatter(text)
    return _clean_text(frontmatter.get("updated_at")) or None


def _write_rendered_idempotent(path: Path, render_with_timestamp: Any) -> str:
    """Write generated Markdown, preserving updated_at when content is unchanged."""
    existing_text = ""
    if path.is_file():
        try:
            existing_text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            existing_text = ""
    if existing_text:
        existing_updated = _existing_updated_at(path)
        candidate = render_with_timestamp(existing_updated)
        if candidate == existing_text:
            return "unchanged"
    rendered = render_with_timestamp(_now_iso())
    _write_text_atomic(path, rendered)
    return "created" if not existing_text else "updated"


def sync_domain_context(
    domains_dir: Path,
    domain: str,
    *,
    max_context_lines: int = DEFAULT_MAX_CONTEXT_LINES,
    sync_memory: bool = True,
    stage_skills: bool = True,
) -> dict[str, Any]:
    """Refresh memory, skills, MEMORY.md and CONTEXT.md for one domain."""
    domains_dir = Path(domains_dir)
    domain_name = normalize_domain(domain)
    domain_root = domains_dir / domain_name
    domain_root.mkdir(parents=True, exist_ok=True)
    store = WikiStore(domains_dir)
    store.ensure_domain(domain_name)
    notes = store.list_notes(domain_name, include_mocs=False)

    if sync_memory:
        memory_summary = sync_memory_from_wiki(domains_dir, domain_name, wiki_notes=notes)
    else:
        memory_summary = {"added": 0, "updated": 0, "unchanged": 0, "memory": load_memory(domains_dir, domain_name)}
    memory = load_memory(domains_dir, domain_name)

    if stage_skills:
        skill_summary = sync_skills(domains_dir, domain_name, wiki_notes=notes)
    else:
        skill_summary = {"domain": domain_name, "candidates": 0, "created": 0, "updated": 0, "unchanged": 0, "skipped": 0, "staged": []}
    skill_summary = {
        **skill_summary,
        "staged": [
            {**record, "path": str(record.get("path"))}
            for record in (skill_summary.get("staged") or [])
        ],
    }
    skills = list_skills(domains_dir, domain_name)
    active_skills = [skill for skill in skills if skill.get("status") == "active"]
    staged_skills = [skill for skill in skills if skill.get("status") == "staged"]
    storyboards = store.list_storyboards(domain_name)

    mem_path = memory_md_path(domains_dir, domain_name)
    memory_action = _write_rendered_idempotent(
        mem_path,
        lambda ts: render_memory_markdown(memory, domain_name, updated_at=ts),
    )

    ctx_path = context_path(domains_dir, domain_name)
    context_action = _write_rendered_idempotent(
        ctx_path,
        lambda ts: render_context_markdown(
            domain_name,
            memory=memory,
            wiki_notes=notes,
            active_skills=active_skills,
            staged_skills=staged_skills,
            storyboards=storyboards,
            max_lines=max_context_lines,
            updated_at=ts,
        ),
    )
    context_lines = 0
    if ctx_path.is_file():
        context_lines = len(ctx_path.read_text(encoding="utf-8", errors="replace").splitlines())
    return {
        "domain": domain_name,
        "context_path": str(ctx_path),
        "memory_path": str(mem_path),
        "memory_json_path": str(memory_json_path(domains_dir, domain_name)),
        "context_lines": context_lines,
        "context_action": context_action,
        "memory_action": memory_action,
        "memory": {
            "baseline": len(memory.get("baseline") or []),
            "experiments": len(memory.get("experiments") or []),
            "ruled_out": len(memory.get("ruled_out") or []),
            "auto_added": memory_summary.get("added", 0),
            "auto_updated": memory_summary.get("updated", 0),
        },
        "skills": skill_summary,
        "active_skills": len(active_skills),
        "staged_skills": len(staged_skills),
        "wiki_notes": len(notes),
        "storyboards": len(storyboards),
    }


def sync_domains(
    domains_dir: Path,
    domains: Iterable[str] | None = None,
    *,
    max_context_lines: int = DEFAULT_MAX_CONTEXT_LINES,
) -> list[dict[str, Any]]:
    domains_dir = Path(domains_dir)
    if domains is None:
        names: set[str] = set()
        if domains_dir.is_dir():
            for child in domains_dir.iterdir():
                if not child.is_dir() or child.name.startswith("."):
                    continue
                if any((child / marker).exists() for marker in ("wiki", "storyboards", "skills", "CONTEXT.md", "memory.json")):
                    names.add(child.name)
        domain_names = sorted(names)
    else:
        domain_names = sorted({normalize_domain(name) for name in domains if str(name).strip()})
    return [
        sync_domain_context(domains_dir, domain_name, max_context_lines=max_context_lines)
        for domain_name in domain_names
    ]


__all__ = [
    "CONTEXT_FILENAME",
    "CONTEXT_SCHEMA_VERSION",
    "DEFAULT_MAX_CONTEXT_LINES",
    "MAX_CONTEXT_LINES",
    "MEMORY_JSON_FILENAME",
    "MEMORY_MD_FILENAME",
    "MEMORY_SCHEMA_VERSION",
    "MEMORY_SECTIONS",
    "MEMORY_SECTION_TITLES",
    "add_memory_entry",
    "context_path",
    "domain_dir",
    "empty_memory",
    "load_memory",
    "memory_json_path",
    "memory_md_path",
    "normalize_memory_section",
    "remove_memory_entry",
    "render_context_markdown",
    "render_memory_markdown",
    "save_memory",
    "sync_domain_context",
    "sync_domains",
    "sync_memory_from_wiki",
]
