"""Explicit KB publish boundary for the local knowledge hub (M5).

The hub (``domains/``, ``inbox/``, ``processed/``, ``state.json``) is local-only
and is never modified by publishing. ``python -m pipeline kb-publish`` reads the
generated atomic wiki notes and translates them into the shared KB:

- Markdown resource stubs -> ``<kb>/markdown/03-Resources/auto/<slug>.md``
- Companion HTML storyboards -> ``<kb>/library/generated/video-summaries/``
  (with their ``assets/<stem>/`` frames)

Publishing is a deliberate human action, never an automatic side effect of an
inbox or context run: the KB is git-synced across devices, so only explicit
publishing keeps the sync window small and the intent obvious.

The KB vocabulary is small and fixed (``05-Meta/frontmatter.md``): the emitted
stub carries only ``title``, ``type: resource``, ``tags``, ``created``,
``updated`` and ``source: eval-storyboard``. Hub-internal properties (``kind``,
``domain``, ``category``, ``summary``, ``sources``, ``storyboards``,
``schema_version``, ``generated_by``, ``updated_at``) stay in the hub.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from pipeline.errors import PipelineCancelled
from pipeline.events import EventCallback, Reporter
from pipeline.naming import slugify_title
from pipeline.wiki import (
    MOC_NOTE_KIND,
    STORYBOARD_NOTE_KIND,
    WIKI_NOTE_KIND,
    normalize_domain,
    parse_frontmatter,
    parse_wiki_note,
)

KB_SOURCE = "eval-storyboard"
KB_TYPE = "resource"
AUTO_SUBDIR = Path("markdown") / "03-Resources" / "auto"
GENERATED_SUBDIR = Path("library") / "generated" / "video-summaries"
DEFAULT_SLUG_FALLBACK = "note"

_WIKI_LINKS_SECTION_RE = re.compile(
    r"\n?\s*<section id=\"wiki-links\".*?</section>",
    re.DOTALL | re.IGNORECASE,
)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PLAIN_SCALAR_RE = re.compile(r"^[\w ./()+-]+$", re.UNICODE)
_AMBIGUOUS_SCALAR_RE = re.compile(r"^(true|false|null|~|[\d.+-])", re.IGNORECASE)
_TAG_SAFE_RE = re.compile(r"[^a-z0-9]+")


@dataclass
class KbPublishRequest:
    """Configuration for one explicit publish run."""

    root: Path = Path(".")
    domains_dir: Path = Path("domains")
    kb_root: Path = field(
        default_factory=lambda: Path(os.environ.get("KB_ROOT", str(Path.home() / "kb")))
    )
    domains: list[str] = field(default_factory=list)
    dry_run: bool = False
    force: bool = False
    reindex: bool = False
    reindex_timeout: int = 600
    quiet: bool = False
    events_jsonl: bool = False

    def resolve(self, value: Path) -> Path:
        path = Path(value)
        return path if path.is_absolute() else (Path(self.root) / path)

    @property
    def domains_path(self) -> Path:
        return self.resolve(self.domains_dir)

    @property
    def kb_path(self) -> Path:
        return Path(self.kb_root)

    @property
    def markdown_path(self) -> Path:
        return self.kb_path / "markdown"

    @property
    def library_path(self) -> Path:
        return self.kb_path / "library"

    @property
    def auto_dir(self) -> Path:
        return self.kb_path / AUTO_SUBDIR

    @property
    def generated_dir(self) -> Path:
        return self.kb_path / GENERATED_SUBDIR


def _now() -> datetime:
    return datetime.now().astimezone()


def _today(now: datetime | None = None) -> str:
    return (now or _now()).date().isoformat()


def _date_part(value: object, fallback: str) -> str:
    text = "" if value is None else str(value).strip()
    match = re.match(r"(\d{4}-\d{2}-\d{2})", text)
    if match:
        return match.group(1)
    return fallback


def _valid_date(value: object) -> str | None:
    text = "" if value is None else str(value).strip()
    return text if _DATE_RE.match(text) else None


def _kb_tag(value: object) -> str:
    text = "" if value is None else str(value).strip().lstrip("#")
    normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    return _TAG_SAFE_RE.sub("-", normalized).strip("-")


def _kb_tags(note: dict[str, Any]) -> list[str]:
    out: list[str] = []

    def add(value: object) -> None:
        tag = _kb_tag(value)
        if tag and tag not in out:
            out.append(tag)

    add("generated")
    add("auto")
    add(note.get("domain") or "")
    note_tags = sorted({tag for tag in (_kb_tag(tag) for tag in (note.get("tags") or [])) if tag})
    for tag in note_tags:
        add(tag)
    return out


def _yaml_scalar(value: object) -> str:
    text = "" if value is None else str(value)
    if (
        text
        and _PLAIN_SCALAR_RE.match(text)
        and text == text.strip()
        and not _AMBIGUOUS_SCALAR_RE.match(text)
    ):
        return text
    return json.dumps(text, ensure_ascii=False)


def _yaml_flow_list(values: Iterable[str]) -> str:
    return "[" + ", ".join(_yaml_scalar(value) for value in values) + "]"


def _clean_source_label(value: object) -> str:
    return re.sub(r"\s+", " ", str(value).replace("\\", "/")).strip()


def _storyboard_name(value: object) -> str | None:
    text = str(value or "").strip().replace("\\", "/")
    if not text or text.startswith(("http://", "https://")):
        return None
    # Hub notes store filenames; tolerate a relative path as well.
    return Path(text).name or None


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(text.encode("utf-8"))
    tmp.replace(path)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def reindex_command(kb_root: Path, vault_dir: Path) -> list[str]:
    """Return the on-demand reindex command for this host, or [] if unavailable."""
    kb_root = Path(kb_root)
    if os.name == "nt":
        script = kb_root / "agents" / "scripts" / "reindex.ps1"
        if script.is_file():
            return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    else:
        script = kb_root / "agents" / "scripts" / "reindex.sh"
        if script.is_file():
            return ["bash", str(script)]

    cli = shutil.which("hermes-scout")
    if not cli:
        if os.name == "nt":
            candidate = Path(os.environ.get("APPDATA", "")) / "uv" / "tools" / "hermes-scout" / "Scripts" / "hermes-scout.exe"
        else:
            candidate = Path.home() / ".local" / "bin" / "hermes-scout"
        if candidate.is_file():
            cli = str(candidate)
    if cli:
        return [cli, "index", str(vault_dir)]
    return []


def run_reindex(kb_root: Path, vault_dir: Path, *, timeout: int = 600) -> dict[str, Any]:
    """Trigger the KB's incremental reindex on demand (no-op if nothing changed)."""
    command = reindex_command(kb_root, vault_dir)
    if not command:
        return {
            "ran": False,
            "ok": False,
            "error": "hermes-scout not found and kb/agents/scripts has no reindex script",
        }
    env = dict(os.environ)
    env["KB_ROOT"] = str(Path(kb_root))
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=max(1, int(timeout)),
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ran": True, "ok": False, "command": command, "error": str(exc)}
    return {
        "ran": True,
        "ok": proc.returncode == 0,
        "command": command,
        "returncode": proc.returncode,
        "stdout": proc.stdout[-4000:],
        "stderr": proc.stderr[-4000:],
    }


def _validate_kb_root(request: KbPublishRequest) -> None:
    kb_root = request.kb_path
    if not kb_root.is_dir():
        raise ValueError(f"KB root does not exist: {kb_root}")
    if not request.markdown_path.is_dir():
        raise ValueError(f"KB root has no markdown/ directory: {kb_root}")
    if not request.library_path.is_dir():
        raise ValueError(f"KB root has no library/ directory: {kb_root}")


def _discover_records(domains_path: Path) -> list[dict[str, Any]]:
    if not domains_path.is_dir():
        return []
    records: list[dict[str, Any]] = []
    domain_dirs = sorted(
        (path for path in domains_path.iterdir() if path.is_dir() and not path.name.startswith(".")),
        key=lambda path: path.name.casefold(),
    )
    for domain_dir in domain_dirs:
        domain = normalize_domain(domain_dir.name)
        wiki_dir = domain_dir / "wiki"
        if not wiki_dir.is_dir():
            continue
        for path in sorted(wiki_dir.glob("*.md"), key=lambda item: item.name.casefold()):
            record = parse_wiki_note(path)
            if record is None:
                continue
            record["domain"] = domain or record.get("domain") or "unclassified"
            records.append(record)
    return records


def discover_notes(request: KbPublishRequest) -> list[dict[str, Any]]:
    """Read every wiki note from the hub without touching it."""
    records = _discover_records(request.domains_path)
    wanted = {normalize_domain(name) for name in request.domains} if request.domains else None
    if wanted is None:
        return records
    return [record for record in records if normalize_domain(str(record.get("domain") or "")) in wanted]


def _allocate_slugs(notes: list[dict[str, Any]]) -> dict[str, str]:
    """Deterministic KB slugs for notes; colliding titles get a domain suffix."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    bases: dict[str, str] = {}
    for note in notes:
        key = str(note["path"])
        base = slugify_title(str(note.get("title") or ""), fallback=DEFAULT_SLUG_FALLBACK)
        bases[key] = base
        grouped.setdefault(base, []).append(note)

    used: set[str] = set()
    slugs: dict[str, str] = {}
    ordered_notes = sorted(
        notes,
        key=lambda item: (
            bases[str(item["path"])],
            str(item.get("domain") or "").casefold(),
            str(item.get("filename") or "").casefold(),
        ),
    )
    for note in ordered_notes:
        key = str(note["path"])
        base = bases[key]
        group_size = len(grouped.get(base, []))
        domain = normalize_domain(str(note.get("domain") or "unclassified"))
        candidate = slugify_title(f"{base}-{domain}", fallback=f"{DEFAULT_SLUG_FALLBACK}-{domain}") if group_size > 1 else base
        target = candidate
        index = 2
        while target.casefold() in used:
            target = f"{candidate}-{index}"
            index += 1
        used.add(target.casefold())
        slugs[key] = target
    return slugs


@dataclass
class _StoryboardPlan:
    domain: str
    source_path: Path
    target_name: str
    source_stem: str
    target_stem: str
    rewrite_assets: bool
    assets_source: Path
    assets_target: Path


def _plan_storyboards(
    notes: list[dict[str, Any]],
    domains_path: Path,
    generated_dir: Path,
) -> tuple[dict[tuple[str, str], _StoryboardPlan], list[dict[str, Any]]]:
    """Map each referenced (domain, filename) to its target and copy plan."""
    sources: dict[tuple[str, str], dict[str, Any]] = {}
    missing: list[dict[str, Any]] = []
    seen_missing: set[tuple[str, str]] = set()
    for note in notes:
        domain = normalize_domain(str(note.get("domain") or "unclassified"))
        for raw in note.get("storyboards") or []:
            name = _storyboard_name(raw)
            if not name:
                continue
            key = (domain, name)
            source_path = domains_path / domain / "storyboards" / name
            if not source_path.is_file():
                if key not in seen_missing:
                    seen_missing.add(key)
                    missing.append({
                        "domain": domain,
                        "storyboard": name,
                        "path": source_path.as_posix(),
                    })
                continue
            sources.setdefault(key, {"domain": domain, "name": name, "path": source_path})

    by_filename: dict[str, list[tuple[str, str]]] = {}
    for key, entry in sources.items():
        by_filename.setdefault(entry["name"].casefold(), []).append(key)

    plans: dict[tuple[str, str], _StoryboardPlan] = {}
    used_names: set[str] = set()
    for key in sorted(
        sources,
        key=lambda item: (
            sources[item]["name"].casefold(),
            sources[item]["domain"].casefold(),
            item[1].casefold(),
        ),
    ):
        entry = sources[key]
        domain = entry["domain"]
        name = entry["name"]
        source_stem = Path(name).stem
        group_size = len(by_filename.get(name.casefold(), []))
        base_stem = slugify_title(f"{source_stem}-{domain}", fallback=source_stem) if group_size > 1 else source_stem
        target_stem = base_stem
        index = 2
        while f"{target_stem}.html".casefold() in used_names:
            target_stem = f"{base_stem}-{index}"
            index += 1
        target_name = f"{target_stem}.html"
        used_names.add(target_name.casefold())
        plans[key] = _StoryboardPlan(
            domain=domain,
            source_path=entry["path"],
            target_name=target_name,
            source_stem=source_stem,
            target_stem=target_stem,
            rewrite_assets=target_stem != source_stem,
            assets_source=entry["path"].parent / "assets" / source_stem,
            assets_target=generated_dir / "assets" / target_stem,
        )
    return plans, missing


def _storyboard_targets(
    note: dict[str, Any],
    plans: dict[tuple[str, str], _StoryboardPlan],
) -> list[str]:
    domain = normalize_domain(str(note.get("domain") or "unclassified"))
    targets: list[str] = []
    for raw in note.get("storyboards") or []:
        name = _storyboard_name(raw)
        if not name:
            continue
        plan = plans.get((domain, name))
        if plan is not None and plan.target_name not in targets:
            targets.append(plan.target_name)
    return targets


def render_kb_stub(
    note: dict[str, Any],
    *,
    slug: str,
    storyboard_targets: Iterable[str],
    created: str,
    updated: str,
    processed: str,
) -> str:
    """Render a KB resource stub using only the vault vocabulary."""
    title = str(note.get("title") or slug).strip() or slug
    tags = _kb_tags(note)
    frontmatter = [
        "---",
        f"title: {_yaml_scalar(title)}",
        f"type: {KB_TYPE}",
        f"tags: {_yaml_flow_list(tags)}",
        f"created: {created}",
        f"updated: {updated}",
        f"source: {KB_SOURCE}",
        "---",
    ]
    lines: list[str] = [""]
    storyboard_body = str(note.get("body") or "").strip()
    storyboard_body_used = False
    if note.get("kind") == STORYBOARD_NOTE_KIND and storyboard_body:
        # Drop the hub-local storyboard link section; KB pointers are added below.
        marker = "\n## Sources\n"
        if marker in storyboard_body:
            storyboard_body = storyboard_body.split(marker, 1)[0].rstrip()
        lines.extend(storyboard_body.splitlines())
        lines.append("")
        storyboard_body_used = True
    else:
        lines.extend([f"# {title}", ""])
        summary = str(note.get("summary") or "").strip()
        if summary:
            lines.extend([summary, ""])
    pointers: list[str] = []
    for raw_source in note.get("sources") or []:
        source = _clean_source_label(raw_source)
        if source:
            pointers.append(f"- source: {source}")
    for target in storyboard_targets:
        pointers.append(f"- html: {GENERATED_SUBDIR.as_posix()}/{target}")
    pointers.append(f"- processed: {processed}")
    if storyboard_body_used:
        lines.extend(["---", ""])
    lines.extend(pointers)
    return "\n".join(frontmatter + lines).rstrip() + "\n"


def _existing_frontmatter(text: str) -> dict[str, Any]:
    try:
        data, _body = parse_frontmatter(text)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _render_storyboard_text(plan: _StoryboardPlan) -> str:
    text = plan.source_path.read_text(encoding="utf-8", errors="replace")
    text = _WIKI_LINKS_SECTION_RE.sub("", text)
    if plan.rewrite_assets:
        text = text.replace(f"assets/{plan.source_stem}", f"assets/{plan.target_stem}")
    return text


def _copy_storyboard_assets(plan: _StoryboardPlan, request: KbPublishRequest) -> int:
    """Copy frame assets recursively; return how many files would be/were written."""
    if not plan.assets_source.is_dir():
        return 0
    written = 0
    for source in sorted(plan.assets_source.rglob("*")):
        if not source.is_file():
            continue
        relative = source.relative_to(plan.assets_source)
        target = plan.assets_target / relative
        data = source.read_bytes()
        if target.is_file():
            try:
                if target.read_bytes() == data:
                    continue
            except OSError:
                pass
        written += 1
        if not request.dry_run:
            _atomic_write_bytes(target, data)
    return written


def publish_kb(
    request: KbPublishRequest,
    *,
    now: datetime | None = None,
    reporter: Reporter | None = None,
    emit: EventCallback | None = None,
) -> dict[str, Any]:
    """Publish hub wiki notes and storyboards into the KB. Returns a summary."""
    _validate_kb_root(request)
    today = _today(now)
    reporter = reporter or Reporter(emit=emit, jsonl=request.events_jsonl, quiet=request.quiet)

    reporter.event(
        "kb_publish_started",
        kb_root=str(request.kb_path),
        domains_path=str(request.domains_path),
        dry_run=request.dry_run,
    )

    # Allocate slugs and storyboard targets across the whole hub first, so a
    # --domain filter never changes a note's target path.
    all_records = _discover_records(request.domains_path)
    wanted = {normalize_domain(name) for name in request.domains} if request.domains else None
    all_publishable: list[dict[str, Any]] = []
    skipped = 0
    for record in all_records:
        selected = wanted is None or normalize_domain(str(record.get("domain") or "")) in wanted
        if record.get("kind") == MOC_NOTE_KIND:
            skipped += int(selected)
            continue
        if not record.get("generated") or record.get("kind") not in (WIKI_NOTE_KIND, STORYBOARD_NOTE_KIND):
            skipped += int(selected)
            continue
        all_publishable.append(record)

    publishable = [
        record for record in all_publishable
        if wanted is None or normalize_domain(str(record.get("domain") or "")) in wanted
    ]
    slugs = _allocate_slugs(all_publishable)
    all_plans, missing_storyboards = _plan_storyboards(
        all_publishable,
        request.domains_path,
        request.generated_dir,
    )
    plans = {
        key: plan
        for key, plan in all_plans.items()
        if wanted is None or key[0] in wanted
    }
    missing_storyboards = [
        item for item in missing_storyboards
        if wanted is None or item["domain"] in wanted
    ]

    summary: dict[str, Any] = {
        "dry_run": request.dry_run,
        "kb_root": str(request.kb_path),
        "notes_created": 0,
        "notes_updated": 0,
        "notes_unchanged": 0,
        "notes_skipped": skipped,
        "notes_published": 0,
        "conflicts": [],
        "storyboards_copied": 0,
        "storyboards_unchanged": 0,
        "storyboards_missing": missing_storyboards,
        "assets_copied": 0,
        "reindex": None,
        "errors": [],
    }

    active_note_paths: set[str] = set()

    for note in sorted(
        publishable,
        key=lambda item: (
            str(item.get("domain") or "").casefold(),
            str(item.get("filename") or "").casefold(),
        ),
    ):
        key = str(note["path"])
        slug = slugs[key]
        domain = normalize_domain(str(note.get("domain") or "unclassified"))
        title = str(note.get("title") or slug).strip() or slug
        target_path = request.auto_dir / f"{slug}.md"
        processed = _date_part(note.get("updated_at"), today)
        targets = _storyboard_targets(note, plans)

        existing_text: str | None = None
        if target_path.is_file():
            try:
                existing_text = target_path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                summary["errors"].append({"path": target_path.as_posix(), "error": str(exc)})
                continue
        existing_fm = _existing_frontmatter(existing_text) if existing_text is not None else {}
        owned = existing_text is not None and str(existing_fm.get("source") or "").strip() == KB_SOURCE

        if existing_text is not None and not owned and not request.force:
            conflict = {
                "path": target_path.as_posix(),
                "title": title,
                "domain": domain,
                "reason": "target exists and was not written by eval-storyboard",
            }
            summary["conflicts"].append(conflict)
            reporter.log(
                f"[kb] Conflict: {target_path} already exists and is not an eval-storyboard stub; skipped (use --force to overwrite).",
                event="kb_note_conflict",
                **conflict,
            )
            continue

        created = (_valid_date(existing_fm.get("created")) if owned else None) or today
        existing_updated = (_valid_date(existing_fm.get("updated")) if owned else None) or today
        unchanged_candidate = render_kb_stub(
            note,
            slug=slug,
            storyboard_targets=targets,
            created=created,
            updated=existing_updated,
            processed=processed,
        )
        if owned and existing_text is not None and existing_text.replace("\r\n", "\n") == unchanged_candidate:
            summary["notes_unchanged"] += 1
            reporter.log(
                f"[kb] Unchanged note '{title}' ({slug})",
                event="kb_note_unchanged",
                domain=domain,
                title=title,
                slug=slug,
                path=target_path.as_posix(),
            )
            active_note_paths.add(key)
            continue

        desired = render_kb_stub(
            note,
            slug=slug,
            storyboard_targets=targets,
            created=created,
            updated=today,
            processed=processed,
        )
        action = "created" if existing_text is None else "updated"
        try:
            if not request.dry_run:
                _atomic_write_text(target_path, desired)
        except OSError as exc:
            summary["errors"].append({"path": target_path.as_posix(), "error": str(exc)})
            continue
        if action == "created":
            summary["notes_created"] += 1
        else:
            summary["notes_updated"] += 1
        summary["notes_published"] += 1
        if request.dry_run:
            verb = "Would create" if action == "created" else "Would update"
        else:
            verb = "Created" if action == "created" else "Updated"
        reporter.log(
            f"[kb] {verb} note '{title}' -> {target_path}",
            event="kb_note_published",
            domain=domain,
            title=title,
            slug=slug,
            action=action,
            path=target_path.as_posix(),
            dry_run=request.dry_run,
        )
        active_note_paths.add(key)

    # Copy storyboards/assets only for notes that were not skipped due to conflicts/errors.
    referenced_plans: dict[tuple[str, str], _StoryboardPlan] = {}
    for note in publishable:
        note_path = str(note["path"])
        if note_path not in active_note_paths:
            continue
        domain = normalize_domain(str(note.get("domain") or "unclassified"))
        for raw in note.get("storyboards") or []:
            name = _storyboard_name(raw)
            if not name:
                continue
            plan = plans.get((domain, name))
            if plan is not None:
                referenced_plans[(domain, name)] = plan

    for _key, plan in sorted(
        referenced_plans.items(),
        key=lambda item: (item[1].target_name.casefold(), item[1].domain.casefold()),
    ):
        target_path = request.generated_dir / plan.target_name
        text = _render_storyboard_text(plan)
        existing = None
        if target_path.is_file():
            try:
                existing = target_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                existing = None
        if existing is not None and existing.replace("\r\n", "\n") == text:
            summary["storyboards_unchanged"] += 1
            reporter.event(
                "kb_storyboard_unchanged",
                domain=plan.domain,
                storyboard=plan.target_name,
                path=target_path.as_posix(),
            )
        else:
            try:
                if not request.dry_run:
                    _atomic_write_text(target_path, text)
            except OSError as exc:
                summary["errors"].append({"path": target_path.as_posix(), "error": str(exc)})
            else:
                summary["storyboards_copied"] += 1
                reporter.log(
                    f"[kb] {'[dry-run] Would copy' if request.dry_run else 'Copied'} storyboard {plan.source_path.name} -> {target_path}",
                    event="kb_storyboard_copied",
                    domain=plan.domain,
                    source=plan.source_path.as_posix(),
                    storyboard=plan.target_name,
                    path=target_path.as_posix(),
                    dry_run=request.dry_run,
                )
        summary["assets_copied"] += _copy_storyboard_assets(plan, request)

    for missing in missing_storyboards:
        reporter.log(
            f"[kb] Storyboard missing in hub: {missing['domain']}/{missing['storyboard']}",
            event="kb_storyboard_missing",
            **missing,
        )

    if request.reindex:
        changed = (
            summary["notes_created"]
            + summary["notes_updated"]
            + summary["storyboards_copied"]
            + summary["assets_copied"]
        ) > 0
        if request.dry_run:
            summary["reindex"] = {"ran": False, "ok": None, "reason": "dry-run"}
            reporter.event("kb_reindex_skipped", reason="dry-run")
        elif not changed:
            summary["reindex"] = {"ran": False, "ok": None, "reason": "no changes"}
            reporter.event("kb_reindex_skipped", reason="no changes")
        else:
            reporter.log(
                "[kb] Reindexing the vault on demand...",
                event="kb_reindex_started",
                kb_root=str(request.kb_path),
                vault=str(request.markdown_path),
            )
            result = run_reindex(request.kb_path, request.markdown_path, timeout=request.reindex_timeout)
            summary["reindex"] = result
            if result.get("ok"):
                reporter.log(
                    "[kb] Reindex complete.",
                    event="kb_reindex_completed",
                    kb_root=str(request.kb_path),
                    command=result.get("command", []),
                )
            else:
                message = result.get("error") or str(result.get("stderr") or result.get("returncode") or "unknown error").strip()
                summary["errors"].append({"path": str(request.markdown_path), "error": f"reindex failed: {message}"})
                reporter.log(
                    f"[kb] Reindex failed: {message}",
                    event="kb_reindex_failed",
                    kb_root=str(request.kb_path),
                    command=result.get("command", []),
                    returncode=result.get("returncode"),
                )

    phase = "Planned (dry-run)" if request.dry_run else "Done"
    reporter.log(
        f"[kb] {phase}: {summary['notes_created']} created, "
        f"{summary['notes_updated']} updated, {summary['notes_unchanged']} unchanged, "
        f"{len(summary['conflicts'])} conflict(s), {summary['storyboards_copied']} storyboard(s) copied.",
        event="kb_publish_completed",
        **summary,
    )
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pipeline kb-publish",
        description=(
            "Publish generated hub wiki notes as KB resource stubs plus companion HTML "
            "storyboards into the shared KB (explicit, one-way, read-only on the hub)."
        ),
    )
    parser.add_argument("--root", type=Path, default=Path("."), help="Knowledge hub root directory (relative paths below resolve under it).")
    parser.add_argument("--domains-dir", type=Path, default=Path("domains"), help="Hub domains directory.")
    parser.add_argument(
        "--kb-root",
        type=Path,
        default=Path(os.environ.get("KB_ROOT", str(Path.home() / "kb"))),
        help="KB root containing markdown/ and library/ (default: $KB_ROOT or ~/kb).",
    )
    parser.add_argument("--domain", action="append", default=[], help="Limit publishing to a hub domain (repeatable).")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be published without writing to the KB.")
    parser.add_argument("--force", action="store_true", help="Overwrite target stubs even when they were not written by eval-storyboard.")
    parser.add_argument("--reindex", action="store_true", help="After writing changes, trigger the KB's on-demand hermes-scout reindex (kb/agents/scripts/reindex.ps1|sh, else hermes-scout).")
    parser.add_argument("--quiet", action="store_true", help="Suppress human/JSONL stdout output (events still go to callbacks).")
    parser.add_argument("--events-jsonl", action="store_true", help="Emit publish events as JSON lines on stdout instead of human logs.")
    return parser


def request_from_args(args: argparse.Namespace) -> KbPublishRequest:
    return KbPublishRequest(
        root=args.root,
        domains_dir=args.domains_dir,
        kb_root=args.kb_root,
        domains=list(args.domain or []),
        dry_run=args.dry_run,
        force=args.force,
        reindex=args.reindex,
        quiet=args.quiet,
        events_jsonl=args.events_jsonl,
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    request = request_from_args(args)
    try:
        summary = publish_kb(request)
    except PipelineCancelled:
        print("KB publish cancelled.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"KB publish failed: {exc}", file=sys.stderr)
        return 1
    return 1 if summary.get("conflicts") or summary.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
