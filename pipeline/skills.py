"""M4 candidate skill detection, staging, human approval and rejection.

Recurring procedural patterns (wiki notes in ``Process/Workflow`` or
``Instructions`` sharing a topical tag or title token across at least two
distinct raw sources) are drafted into modular ``SKILL.md`` files under::

    domains/<domain>/skills/_staging/<slug>/SKILL.md

Nothing staged is active automatically. A human reviews and promotes a skill to
``domains/<domain>/skills/<slug>/SKILL.md`` (active) or rejects it into
``domains/<domain>/skills/_rejected/<slug>/SKILL.md``. Active and rejected
slugs are not re-staged automatically.
"""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from pipeline.naming import slugify_title
from pipeline.render_md import render_frontmatter
from pipeline.wiki import GENERATED_BY, WikiStore, normalize_domain, normalize_title, parse_frontmatter

SKILL_SCHEMA_VERSION = 1
SKILL_FILENAME = "SKILL.md"
STAGING_DIR_NAME = "_staging"
REJECTED_DIR_NAME = "_rejected"
PROCEDURAL_CATEGORIES = {"Process/Workflow", "Instructions"}
MIN_SKILL_SOURCES = 2
MIN_SKILL_NOTES = 2
MAX_SKILL_CANDIDATES = 5

_GENERIC_TAGS = {
    "moc", "process", "workflow", "process/workflow", "instruction", "instructions",
    "guide", "guides", "howto", "how-to", "steps", "procedure", "tutorial", "notes",
    "note", "wiki", "topic", "general",
}
_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "your", "you",
    "are", "was", "were", "how", "what", "when", "where", "why", "not", "but",
    "can", "will", "use", "using", "used", "its", "their", "then", "than", "also",
    "more", "most", "less", "over", "under", "about", "after", "before", "between",
    "through", "while", "without", "within", "each", "every", "one", "two", "all",
    "any", "only", "via", "per", "as", "at", "by", "in", "is", "it", "of", "on",
    "or", "to", "an", "a", "be", "do", "does", "if", "guide", "steps", "step",
    "process", "workflow", "instruction", "instructions", "procedure", "using",
}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _clean_text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _as_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        entries = list(value)
    else:
        entries = [value]
    out: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        text = _clean_text(entry)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            out.append(text)
    return out


def _unique_strings(values: Iterable[object]) -> list[str]:
    return _as_list(list(values))


def skills_root(domains_dir: Path, domain: str) -> Path:
    return Path(domains_dir) / normalize_domain(domain) / "skills"


def staging_root(domains_dir: Path, domain: str) -> Path:
    return skills_root(domains_dir, domain) / STAGING_DIR_NAME


def rejected_root(domains_dir: Path, domain: str) -> Path:
    return skills_root(domains_dir, domain) / REJECTED_DIR_NAME


def active_skill_path(domains_dir: Path, domain: str, slug: str) -> Path:
    return skills_root(domains_dir, domain) / slug / SKILL_FILENAME


def staged_skill_path(domains_dir: Path, domain: str, slug: str) -> Path:
    return staging_root(domains_dir, domain) / slug / SKILL_FILENAME


def rejected_skill_path(domains_dir: Path, domain: str, slug: str) -> Path:
    return rejected_root(domains_dir, domain) / slug / SKILL_FILENAME


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def note_source_keys(note: dict[str, Any]) -> list[str]:
    """Distinct raw capture labels backing a wiki note (bundle refs collapsed to the capture)."""
    keys: list[str] = []
    for raw in note.get("sources") or []:
        text = _clean_text(raw)
        if not text:
            continue
        base = text.split(" (sources:", 1)[0].strip()
        if base and base not in keys:
            keys.append(base)
    return keys


def _title_tokens(title: str) -> set[str]:
    return {
        token for token in re.findall(r"[a-z0-9]+", title.casefold())
        if len(token) >= 4 and token not in _STOPWORDS
    }


def _display_from_key(key: str) -> str:
    return " ".join(part.capitalize() for part in re.split(r"[-_\s]+", key.strip()) if part)


def _candidate_from_group(
    *,
    domain: str,
    group_key: str,
    display: str,
    notes: list[dict[str, Any]],
    all_notes: list[dict[str, Any]],
) -> dict[str, Any]:
    title = _display_from_key(display) or "Recurring Procedure"
    name = slugify_title(title, fallback="skill", max_length=60)
    tags: list[str] = [display] if group_key.startswith("tag:") else []
    sources: list[str] = []
    source_notes: list[str] = []
    steps: list[str] = []
    related: list[dict[str, Any]] = []
    for note in sorted(notes, key=lambda item: str(item.get("title", "")).casefold()):
        note_tags = note.get("tags") or []
        tags.extend(str(tag) for tag in note_tags if str(tag).strip().casefold() not in _GENERIC_TAGS)
        sources.extend(note_source_keys(note))
        note_title = _clean_text(note.get("title")) or _clean_text(note.get("link_target"))
        if note_title and note_title not in source_notes:
            source_notes.append(note_title)
        note_points = [str(point).strip() for point in (note.get("key_points") or []) if str(point).strip()]
        if not note_points and _clean_text(note.get("summary")):
            note_points = [_clean_text(note.get("summary"))]
        for point in note_points:
            if point not in steps:
                steps.append(point)
        related.append({
            "title": note_title,
            "link_target": _clean_text(note.get("link_target")) or note_title,
            "summary": _clean_text(note.get("summary")),
            "category": _clean_text(note.get("category")),
            "tags": list(note_tags),
        })
    # Related pitfalls/guardrail notes with shared tags (kept as review context, not procedure steps).
    note_tags_norm = {str(tag).casefold() for note in notes for tag in (note.get("tags") or [])}
    pitfalls: list[dict[str, Any]] = []
    if note_tags_norm:
        for other in all_notes:
            if other in notes:
                continue
            if _clean_text(other.get("category")) != "Pitfall":
                continue
            if not ({str(tag).casefold() for tag in (other.get("tags") or [])} & note_tags_norm):
                continue
            pitfalls.append({
                "title": _clean_text(other.get("title")),
                "link_target": _clean_text(other.get("link_target")) or _clean_text(other.get("title")),
                "summary": _clean_text(other.get("summary")),
            })
    distinct_sources = _unique_strings(sources)
    description = (
        f"Recurring procedural pattern '{display}' drawn from {len(notes)} wiki notes "
        f"across {len(distinct_sources)} source capture(s)."
    )
    return {
        "name": name,
        "slug": name,
        "title": title,
        "description": description,
        "domain": normalize_domain(domain),
        "group_key": group_key,
        "tags": _unique_strings(tags)[:10],
        "sources": distinct_sources,
        "source_notes": source_notes,
        "steps": steps,
        "related_notes": related,
        "pitfalls": pitfalls,
        "note_count": len(notes),
        "source_count": len(distinct_sources),
    }


def detect_skill_candidates(
    domain: str,
    notes: list[dict[str, Any]],
    *,
    min_sources: int = MIN_SKILL_SOURCES,
    min_notes: int = MIN_SKILL_NOTES,
    max_candidates: int = MAX_SKILL_CANDIDATES,
) -> list[dict[str, Any]]:
    """Find recurring procedural groups (>= min_notes notes from >= min_sources captures)."""
    all_notes = [note for note in notes if isinstance(note, dict)]
    procedural = [
        note for note in all_notes
        if _clean_text(note.get("category")) in PROCEDURAL_CATEGORIES
        and _clean_text(note.get("title"))
    ]
    if len(procedural) < min_notes:
        return []

    groups: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    for note in procedural:
        for tag in note.get("tags") or []:
            display = _clean_text(tag)
            key = display.casefold()
            if not display or key in _GENERIC_TAGS:
                continue
            group_key = f"tag:{key}"
            _, bucket = groups.get(group_key, (display, []))
            if note not in bucket:
                bucket.append(note)
            groups[group_key] = (display, bucket)
        for token in _title_tokens(_clean_text(note.get("title"))):
            group_key = f"token:{token}"
            _, bucket = groups.get(group_key, (token, []))
            if note not in bucket:
                bucket.append(note)
            groups[group_key] = (token, bucket)

    scored: list[tuple[int, int, str, str, list[dict[str, Any]]]] = []
    for group_key, (display, bucket) in groups.items():
        if len(bucket) < min_notes:
            continue
        distinct_sources = {
            source for note in bucket for source in note_source_keys(note)
        }
        if len(distinct_sources) < min_sources:
            continue
        score = len(bucket) * 2 + len(distinct_sources) * 3 + (2 if group_key.startswith("tag:") else 0)
        scored.append((score, len(bucket), group_key, display, bucket))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]))

    candidates: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()
    seen_signatures: set[tuple[str, ...]] = set()
    for _score, _count, group_key, display, bucket in scored:
        signature = tuple(sorted(normalize_title(str(note.get("title") or "")) for note in bucket))
        if signature in seen_signatures:
            continue
        candidate = _candidate_from_group(
            domain=domain,
            group_key=group_key,
            display=display,
            notes=bucket,
            all_notes=all_notes,
        )
        if candidate["slug"] in seen_slugs:
            continue
        seen_slugs.add(candidate["slug"])
        seen_signatures.add(signature)
        candidates.append(candidate)
        if len(candidates) >= max_candidates:
            break
    return candidates


def render_skill_markdown(
    candidate: dict[str, Any],
    *,
    status: str = "staged",
    created_at: str | None = None,
    updated_at: str | None = None,
    approved_at: str | None = None,
    approved_by: str | None = None,
    rejected_at: str | None = None,
    rejection_reason: str | None = None,
) -> str:
    title = _clean_text(candidate.get("title")) or "Recurring Procedure"
    name = _clean_text(candidate.get("name")) or slugify_title(title, fallback="skill")
    updated = updated_at or _now_iso()
    created = created_at or updated
    fields: dict[str, Any] = {
        "name": name,
        "title": title,
        "description": _clean_text(candidate.get("description")),
        "domain": normalize_domain(str(candidate.get("domain") or "unclassified")),
        "kind": "skill",
        "status": status,
        "tags": _as_list(candidate.get("tags") or []),
        "sources": _as_list(candidate.get("sources") or []),
        "source_notes": _as_list(candidate.get("source_notes") or []),
        "schema_version": SKILL_SCHEMA_VERSION,
        "generated_by": GENERATED_BY,
        "created_at": created,
        "updated_at": updated,
    }
    if approved_at:
        fields["approved_at"] = approved_at
    if approved_by:
        fields["approved_by"] = approved_by
    if rejected_at:
        fields["rejected_at"] = rejected_at
    if rejection_reason:
        fields["rejection_reason"] = rejection_reason

    status_note = {
        "staged": "Candidate skill — pending human review. Do not treat as active until approved/promoted.",
        "active": "Approved active skill — safe to load for matching tasks in this domain.",
        "rejected": "Rejected candidate skill — kept for audit only; do not activate.",
    }.get(status, f"Skill status: {status}.")

    lines = [
        f"# {title}",
        "",
        f"> {status_note}",
        "",
        f"**Description:** {_clean_text(candidate.get('description'))}",
        "",
        "## When To Use",
        "",
        f"Use this skill when working in `{normalize_domain(str(candidate.get('domain') or 'unclassified'))}` on recurring tasks related to **{title}**.",
        "",
    ]
    steps = _as_list(candidate.get("steps") or [])
    if steps:
        lines.extend(["## Procedure", ""])
        for index, step in enumerate(steps, start=1):
            lines.append(f"{index}. {step}")
        lines.append("")
    related = candidate.get("related_notes") or []
    if related:
        lines.extend(["## Related Wiki Notes", ""])
        for note in related:
            target = _clean_text(note.get("link_target")) or _clean_text(note.get("title"))
            summary = _clean_text(note.get("summary"))
            suffix = f" — {summary}" if summary else ""
            lines.append(f"- [[{target}]]{suffix}")
        lines.append("")
    pitfalls = candidate.get("pitfalls") or []
    if pitfalls:
        lines.extend(["## Guardrails", ""])
        for note in pitfalls:
            target = _clean_text(note.get("link_target")) or _clean_text(note.get("title"))
            summary = _clean_text(note.get("summary"))
            suffix = f" — {summary}" if summary else ""
            lines.append(f"- [[{target}]]{suffix}")
        lines.append("")
    sources = _as_list(candidate.get("sources") or [])
    if sources:
        lines.extend(["## Sources", ""])
        for source in sources:
            lines.append(f"- `{source}`")
        lines.append("")
    if status == "staged":
        lines.extend([
            "## Review",
            "",
            "Staged skills require explicit human approval before activation:",
            "",
            f"- Approve: `python -m pipeline context skills approve --domain {normalize_domain(str(candidate.get('domain') or 'unclassified'))} --slug {name}`",
            f"- Reject: `python -m pipeline context skills reject --domain {normalize_domain(str(candidate.get('domain') or 'unclassified'))} --slug {name}`",
            "",
        ])
    elif status == "rejected" and rejection_reason:
        lines.extend(["## Rejection", "", rejection_reason, ""])
    body = "\n".join(lines).rstrip() + "\n"
    return render_frontmatter(fields) + body


def parse_skill(path: Path, *, domain: str | None = None) -> dict[str, Any] | None:
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    frontmatter, body = parse_frontmatter(text)
    slug = target.parent.name
    heading = ""
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            heading = stripped[2:].strip()
            break
    resolved_domain = _clean_text(frontmatter.get("domain"))
    if not resolved_domain:
        parts = target.parts
        if "skills" in parts:
            idx = parts.index("skills")
            if idx > 0 and not parts[idx - 1].startswith("."):
                resolved_domain = parts[idx - 1]
    if not resolved_domain:
        resolved_domain = normalize_domain(domain or "unclassified")
    status = _clean_text(frontmatter.get("status"))
    if not status:
        parent_name = target.parent.parent.name if target.parent.parent else ""
        if parent_name == STAGING_DIR_NAME:
            status = "staged"
        elif parent_name == REJECTED_DIR_NAME:
            status = "rejected"
        else:
            status = "active"
    return {
        "path": target,
        "slug": slug,
        "name": _clean_text(frontmatter.get("name")) or slug,
        "title": _clean_text(frontmatter.get("title")) or heading or slug,
        "description": _clean_text(frontmatter.get("description")),
        "domain": normalize_domain(resolved_domain or (domain or "unclassified")),
        "status": status,
        "tags": _as_list(frontmatter.get("tags")),
        "sources": _as_list(frontmatter.get("sources")),
        "source_notes": _as_list(frontmatter.get("source_notes")),
        "created_at": _clean_text(frontmatter.get("created_at")),
        "updated_at": _clean_text(frontmatter.get("updated_at")),
        "approved_at": _clean_text(frontmatter.get("approved_at")),
        "approved_by": _clean_text(frontmatter.get("approved_by")),
        "rejected_at": _clean_text(frontmatter.get("rejected_at")),
        "rejection_reason": _clean_text(frontmatter.get("rejection_reason")),
        "generated": _clean_text(frontmatter.get("generated_by")) == GENERATED_BY,
        "text": text,
        "body": body,
    }


def list_skills(domains_dir: Path, domain: str | None = None) -> list[dict[str, Any]]:
    """List active, staged and rejected skills across domains."""
    root = Path(domains_dir)
    if domain:
        domains = [normalize_domain(domain)]
    elif root.is_dir():
        domains = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    else:
        domains = []
    records: list[dict[str, Any]] = []
    for name in domains:
        domain_root = root / name / "skills"
        if not domain_root.is_dir():
            continue
        for child in sorted(domain_root.iterdir(), key=lambda p: p.name.casefold()):
            if not child.is_dir():
                continue
            if child.name == STAGING_DIR_NAME:
                state = "staged"
            elif child.name == REJECTED_DIR_NAME:
                state = "rejected"
            else:
                state = "active"
            if state in ("staged", "rejected"):
                for skill_dir in sorted(child.iterdir(), key=lambda p: p.name.casefold()):
                    if not skill_dir.is_dir():
                        continue
                    path = skill_dir / SKILL_FILENAME
                    if not path.is_file():
                        continue
                    record = parse_skill(path, domain=name)
                    if record is not None:
                        record["status"] = state
                        record["state"] = state
                        records.append(record)
            else:
                path = child / SKILL_FILENAME
                if not path.is_file():
                    continue
                record = parse_skill(path, domain=name)
                if record is not None:
                    record["status"] = "active"
                    record["state"] = "active"
                    records.append(record)
    order = {"staged": 0, "active": 1, "rejected": 2}
    records.sort(key=lambda item: (item["domain"], order.get(item.get("status", "active"), 9), item["slug"]))
    return records


def sync_skills(
    domains_dir: Path,
    domain: str,
    *,
    wiki_notes: list[dict[str, Any]] | None = None,
    min_sources: int = MIN_SKILL_SOURCES,
    min_notes: int = MIN_SKILL_NOTES,
    max_candidates: int = MAX_SKILL_CANDIDATES,
) -> dict[str, Any]:
    """Detect recurring procedural patterns and create/update staged SKILL.md candidates."""
    domain_name = normalize_domain(domain)
    if wiki_notes is None:
        wiki_notes = WikiStore(domains_dir).list_notes(domain_name, include_mocs=False)
    active_slugs: set[str] = set()
    rejected_slugs: set[str] = set()
    skills_dir = skills_root(domains_dir, domain_name)
    if skills_dir.is_dir():
        for child in skills_dir.iterdir():
            if not child.is_dir():
                continue
            if child.name == STAGING_DIR_NAME:
                continue
            if child.name == REJECTED_DIR_NAME:
                for record in list_skills(domains_dir, domain_name):
                    if record.get("status") == "rejected":
                        rejected_slugs.add(record["slug"])
                        rejected_slugs.add(str(record.get("name") or ""))
                continue
            if (child / SKILL_FILENAME).is_file():
                parsed = parse_skill(child / SKILL_FILENAME, domain=domain_name)
                active_slugs.add(child.name)
                if parsed:
                    active_slugs.add(str(parsed.get("name") or ""))
    for record in list_skills(domains_dir, domain_name):
        if record.get("status") == "rejected":
            rejected_slugs.add(record["slug"])
            rejected_slugs.add(str(record.get("name") or ""))
        elif record.get("status") == "active":
            active_slugs.add(record["slug"])
            active_slugs.add(str(record.get("name") or ""))

    candidates = detect_skill_candidates(
        domain_name,
        wiki_notes,
        min_sources=min_sources,
        min_notes=min_notes,
        max_candidates=max_candidates,
    )
    created = updated = unchanged = skipped = 0
    staged: list[dict[str, Any]] = []
    for candidate in candidates:
        slug = candidate["slug"]
        if slug in active_slugs or slug in rejected_slugs:
            skipped += 1
            continue
        path = staged_skill_path(domains_dir, domain_name, slug)
        existing_text = ""
        existing_record = None
        if path.is_file():
            try:
                existing_text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                existing_text = ""
            existing_record = parse_skill(path, domain=domain_name)
        created_at = (existing_record or {}).get("created_at") or None
        updated_at = (existing_record or {}).get("updated_at") or None
        # Preserve stable timestamps when only the content is unchanged.
        rendered_same = render_skill_markdown(
            candidate,
            status="staged",
            created_at=created_at,
            updated_at=updated_at or created_at,
        )
        if existing_text and rendered_same == existing_text:
            action = "unchanged"
            unchanged += 1
        else:
            if existing_record is None:
                action = "created"
                created += 1
            else:
                action = "updated"
                updated += 1
            rendered = render_skill_markdown(
                candidate,
                status="staged",
                created_at=created_at,
                updated_at=_now_iso() if existing_record is not None else None,
            )
            _write_text_atomic(path, rendered)
            existing_text = rendered
        record = parse_skill(path, domain=domain_name) or {
            "path": path, "slug": slug, "name": candidate["name"], "title": candidate["title"],
            "domain": domain_name, "status": "staged", "action": action,
        }
        record["action"] = action
        staged.append(record)
    return {
        "domain": domain_name,
        "candidates": len(candidates),
        "created": created,
        "updated": updated,
        "unchanged": unchanged,
        "skipped": skipped,
        "staged": staged,
    }


def _apply_skill_status_body(text: str, status: str, rejection_reason: str = "") -> str:
    staged_note = "> Candidate skill — pending human review. Do not treat as active until approved/promoted."
    if staged_note in text:
        if status == "active":
            text = text.replace(
                staged_note,
                "> Approved active skill — safe to load for matching tasks in this domain.",
            )
        elif status == "rejected":
            text = text.replace(
                staged_note,
                "> Rejected candidate skill — kept for audit only; do not activate.",
            )
    if status == "active":
        text = re.sub(r"\n## Review\n.*\Z", "\n", text, flags=re.DOTALL)
    elif status == "rejected":
        reason_text = _clean_text(rejection_reason) or "Rejected during human review."
        replacement = f"\n## Rejection\n\n{reason_text}\n"
        if "\n## Review\n" in text:
            text = re.sub(r"\n## Review\n.*\Z", replacement, text, flags=re.DOTALL)
        else:
            text = text.rstrip() + "\n" + replacement
    return text.rstrip() + "\n"


def _update_skill_frontmatter(
    path: Path,
    updates: dict[str, Any],
    *,
    status_body: str | None = None,
    rejection_reason: str = "",
) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    frontmatter, body = parse_frontmatter(text)
    frontmatter.update(updates)
    rendered = render_frontmatter(frontmatter) + body.lstrip("\n")
    if status_body:
        rendered = _apply_skill_status_body(rendered, status_body, rejection_reason)
    return rendered


def promote_skill(domains_dir: Path, domain: str, slug: str) -> dict[str, Any]:
    """Human approval: move a staged skill into the active skills directory."""
    domain_name = normalize_domain(domain)
    slug = _clean_text(slug)
    active = active_skill_path(domains_dir, domain_name, slug)
    if active.exists() or active.parent.exists():
        raise FileExistsError(f"Skill already active: {active}")
    staged = staged_skill_path(domains_dir, domain_name, slug)
    if not staged.is_file():
        raise FileNotFoundError(f"Staged skill not found: {staged}")
    skills_root(domains_dir, domain_name).mkdir(parents=True, exist_ok=True)
    shutil.move(str(staged.parent), str(active.parent))
    now = _now_iso()
    updated_text = _update_skill_frontmatter(active, {
        "status": "active",
        "approved_at": now,
        "approved_by": "human",
        "updated_at": now,
    }, status_body="active")
    _write_text_atomic(active, updated_text)
    record = parse_skill(active, domain=domain_name)
    assert record is not None
    return record


def reject_skill(domains_dir: Path, domain: str, slug: str, *, reason: str = "") -> dict[str, Any]:
    """Human rejection: move a staged skill into _rejected so it is not re-staged."""
    domain_name = normalize_domain(domain)
    slug = _clean_text(slug)
    staged = staged_skill_path(domains_dir, domain_name, slug)
    if not staged.is_file():
        raise FileNotFoundError(f"Staged skill not found: {staged}")
    rejected = rejected_skill_path(domains_dir, domain_name, slug)
    if rejected.exists() or rejected.parent.exists():
        raise FileExistsError(f"Skill already rejected: {rejected}")
    rejected_root(domains_dir, domain_name).mkdir(parents=True, exist_ok=True)
    shutil.move(str(staged.parent), str(rejected.parent))
    now = _now_iso()
    updates: dict[str, Any] = {
        "status": "rejected",
        "rejected_at": now,
        "updated_at": now,
    }
    if reason:
        updates["rejection_reason"] = reason
    updated_text = _update_skill_frontmatter(
        rejected,
        updates,
        status_body="rejected",
        rejection_reason=reason,
    )
    _write_text_atomic(rejected, updated_text)
    record = parse_skill(rejected, domain=domain_name)
    assert record is not None
    return record


__all__ = [
    "MAX_SKILL_CANDIDATES",
    "MIN_SKILL_NOTES",
    "MIN_SKILL_SOURCES",
    "PROCEDURAL_CATEGORIES",
    "REJECTED_DIR_NAME",
    "SKILL_FILENAME",
    "SKILL_SCHEMA_VERSION",
    "STAGING_DIR_NAME",
    "active_skill_path",
    "detect_skill_candidates",
    "list_skills",
    "note_source_keys",
    "parse_skill",
    "promote_skill",
    "reject_skill",
    "rejected_skill_path",
    "render_skill_markdown",
    "skills_root",
    "staged_skill_path",
    "staging_root",
    "sync_skills",
]
