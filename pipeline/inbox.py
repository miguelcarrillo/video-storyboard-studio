"""Periodic inbox processor for the M3 knowledge hub.

Drop raw captures (videos, screenshots, topic image folders) into
``inbox/<domain>/...`` or ``inbox/`` / ``inbox/unclassified/...`` and run
``python -m pipeline inbox``. The processor:

- discovers supported inbox items and hashes their content (SHA-256);
- skips unchanged items using the idempotent ``state.json`` registry;
- routes explicit domain folders directly, auto-classifies unclassified items
  using ``shared/CONTEXT_INDEX.md`` keywords, and falls back safely;
- runs the existing M1/M2 extraction pipelines under hidden provenance logs
  (``work/_logs/<item>/`` with trajectory, events and run metadata);
- maps extracted takeaways into atomic Obsidian notes under
  ``domains/<domain>/wiki/``, links related notes with valid ``[[wikilinks]]``,
  builds MOC indexes when a tag accumulates enough notes, and writes companion
  HTML storyboards (with bidirectional wiki backlinks) under
  ``domains/<domain>/storyboards/``;
- archives completed raw inputs under ``processed/`` (preserving relative paths
  with collision-safe suffixing).

After the wiki sync, the M4 pipeline automatically refreshes each domain's
``memory.json`` / ``MEMORY.md`` / ``CONTEXT.md`` and stages recurring skill
candidates (``pipeline.context`` + ``pipeline.skills``); nothing is promoted to
active without human approval.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator

from pipeline.bundle import run_bundle_job as run_bundle_pipeline
from pipeline.config import (
    DEFAULT_CHUNK_MODE,
    DEFAULT_CHUNK_OVERLAP_SEC,
    DEFAULT_CHUNK_SEC,
    DEFAULT_CHUNK_THRESHOLD_SEC,
    DEFAULT_DEVICE,
    DEFAULT_FILENAME_MODE,
    DEFAULT_HASH_THRESHOLD,
    DEFAULT_MAX_RETRIES,
    DEFAULT_MAX_WIDTH,
    DEFAULT_MAX_WORKERS,
    DEFAULT_MOC_MIN_NOTES,
    DEFAULT_OUTPUT_LANGUAGE,
    DEFAULT_SAMPLE_FPS,
    DEFAULT_SLUG_MAX_LENGTH,
    DEFAULT_WHISPER_MODEL,
)
from pipeline.errors import FatalError, PipelineCancelled, check_cancelled
from pipeline.events import EventCallback, Reporter, now_iso
from pipeline.images import IMAGE_EXTS, make_image_record, process_image_file
from pipeline.render_md import render_storyboard_markdown
from pipeline.schema import SUPPORTED_LANGUAGES, normalized_item_from_moment
from pipeline.video import VIDEO_EXTS, process_video, render_storyboard_html
from pipeline.workspace import inbox_logs_dir
from pipeline.wiki import (
    WikiStore,
    inject_storyboard_wiki_links,
    normalize_domain,
)

STATE_VERSION = 1
LOGS_DIR_NAME = "_logs"
CONTEXT_INDEX_NAME = "CONTEXT_INDEX.md"
DEFAULT_DOMAIN = "unclassified"

EXPLICIT_DOMAIN_SKIP = {"unclassified"}

DEFAULT_CONTEXT_INDEX_TEMPLATE = """# Context Index

Global routing map across domains. Inbox items can be routed explicitly by
dropping them into `inbox/<domain>/...`, or auto-classified when dropped in
`inbox/` or `inbox/unclassified/` using the domain names and keywords below.

## Domains

- `backend-development` — APIs, databases, backend services, Python, FastAPI, SQL, deployment, testing.
- `digital-business` — SaaS, pricing, marketing, sales, product, strategy, growth.
- `video-production` — video editing, animation, motion graphics, ffmpeg, audio, YouTube, faceless video.
"""


@dataclass
class InboxRequest:
    """Configuration for one inbox processing run."""

    root: Path = Path(".")
    inbox_dir: Path = Path("inbox")
    processed_dir: Path = Path("processed")
    domains_dir: Path = Path("domains")
    shared_dir: Path = Path("shared")
    work_dir: Path = Path("work")
    state_file: Path = Path("state.json")
    video_prompt_file: Path = Path("prompts/agent_final.md")
    image_prompt_file: Path = Path("prompts/screenshot_final.md")
    bundle_prompt_file: Path = Path("prompts/bundle_final.md")
    excluded_dir: Path = Path("excluded")
    output_language: str = DEFAULT_OUTPUT_LANGUAGE
    model: str | None = None
    attach: str | None = None
    whisper_model: str = DEFAULT_WHISPER_MODEL
    device: str = DEFAULT_DEVICE
    sample_fps: float = DEFAULT_SAMPLE_FPS
    hash_threshold: int = DEFAULT_HASH_THRESHOLD
    max_width: int = DEFAULT_MAX_WIDTH
    skip_prep: bool = False
    chunk_mode: str = DEFAULT_CHUNK_MODE
    chunk_threshold_sec: float = DEFAULT_CHUNK_THRESHOLD_SEC
    chunk_sec: float = DEFAULT_CHUNK_SEC
    overlap_sec: float = DEFAULT_CHUNK_OVERLAP_SEC
    max_retries: int = DEFAULT_MAX_RETRIES
    force_rechunk: bool = False
    max_workers: int = DEFAULT_MAX_WORKERS
    filename_mode: str = DEFAULT_FILENAME_MODE
    slug_max_length: int = DEFAULT_SLUG_MAX_LENGTH
    archive: bool = True
    force: bool = False
    dry_run: bool = False
    moc_min_notes: int = DEFAULT_MOC_MIN_NOTES
    default_domain: str = DEFAULT_DOMAIN
    quiet: bool = False
    events_jsonl: bool = False

    def resolve(self, value: Path) -> Path:
        path = Path(value)
        return path if path.is_absolute() else (Path(self.root) / path)

    @property
    def inbox_path(self) -> Path:
        return self.resolve(self.inbox_dir)

    @property
    def processed_path(self) -> Path:
        return self.resolve(self.processed_dir)

    @property
    def domains_path(self) -> Path:
        return self.resolve(self.domains_dir)

    @property
    def shared_path(self) -> Path:
        return self.resolve(self.shared_dir)

    @property
    def work_path(self) -> Path:
        return self.resolve(self.work_dir)

    @property
    def state_path(self) -> Path:
        return self.resolve(self.state_file)

    @property
    def excluded_path(self) -> Path:
        return self.resolve(self.excluded_dir)

    def prompt_path(self, value: Path) -> Path:
        path = Path(value)
        if path.is_absolute():
            return path
        if path.exists():
            return path
        candidate = Path(self.root) / path
        return candidate if candidate.exists() else path

    def summary(self) -> dict[str, Any]:
        return {
            "root": str(self.root),
            "inbox_dir": str(self.inbox_path),
            "processed_dir": str(self.processed_path),
            "domains_dir": str(self.domains_path),
            "shared_dir": str(self.shared_path),
            "work_dir": str(self.work_path),
            "state_file": str(self.state_path),
            "output_language": self.output_language,
            "archive": self.archive,
            "force": self.force,
            "dry_run": self.dry_run,
            "moc_min_notes": self.moc_min_notes,
        }


# ---------------------------------------------------------------------------
# State registry
# ---------------------------------------------------------------------------


def empty_state() -> dict[str, Any]:
    return {"version": STATE_VERSION, "updated_at": None, "items": {}}


def load_state(path: Path) -> dict[str, Any]:
    target = Path(path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty_state()
    if not isinstance(data, dict):
        return empty_state()
    items = data.get("items")
    if not isinstance(items, dict):
        items = {}
    return {
        "version": int(data.get("version", STATE_VERSION) or STATE_VERSION),
        "updated_at": data.get("updated_at"),
        "items": {str(key): value for key, value in items.items() if isinstance(value, dict)},
    }


def save_state(path: Path, state: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": STATE_VERSION,
        "updated_at": now_iso(),
        "items": state.get("items", {}),
    }
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)


# ---------------------------------------------------------------------------
# Hashing, logging, paths
# ---------------------------------------------------------------------------


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def item_sha256(path: Path) -> str:
    """SHA-256 of a file, or a deterministic tree hash for a bundle folder."""
    target = Path(path)
    if target.is_file():
        return file_sha256(target)
    if target.is_dir():
        digest = hashlib.sha256()
        files = sorted(
            (p for p in target.rglob("*") if p.is_file()),
            key=lambda p: p.relative_to(target).as_posix().casefold(),
        )
        for file_path in files:
            rel = file_path.relative_to(target).as_posix()
            digest.update(rel.encode("utf-8"))
            digest.update(b"\0")
            digest.update(file_sha256(file_path).encode("ascii"))
            digest.update(b"\n")
        return digest.hexdigest()
    raise FileNotFoundError(f"Inbox item not found: {target}")


def state_item_key(kind: str, digest: str) -> str:
    """Content-addressed state key: renaming or moving an inbox item keeps its record."""
    return f"{kind}:{digest}"


def make_item_slug(key: str) -> str:
    normalized = str(key).replace("\\", "/").strip("/")
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", normalized).strip("-._").lower()[:60] or "item"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:8]
    return f"{stem}-{digest}"


def _display_path(path: Path, root: Path) -> str:
    target = Path(path)
    try:
        return target.resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return target.as_posix()


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------------------
# Context index + domain routing
# ---------------------------------------------------------------------------


def parse_context_index(text: str) -> dict[str, dict[str, Any]]:
    """Parse a simple Markdown domain routing map into ``{domain: info}``.

    Supported forms (any mix):
    - ``- `domain-name` — keywords/description``
    - ``- domain-name: keywords/description``
    - ``| `domain-name` | keywords/description |``
    - ``## domain-name`` heading followed by description/bullets
    """
    domains: dict[str, dict[str, Any]] = {}
    current_heading: str | None = None
    heading_lines: dict[str, list[str]] = {}

    generic_headings = {"context index", "domains", "routing map", "global routing map"}

    def ensure(name: str, description: str = "") -> None:
        domain = normalize_domain(name)
        if not domain or domain in generic_headings:
            return
        info = domains.setdefault(domain, {"description": "", "keywords": []})
        if description:
            info["description"] = (info["description"] + " " + description).strip()

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
            current_heading = heading if heading.casefold() not in generic_headings else None
            if current_heading:
                ensure(current_heading)
                heading_lines.setdefault(normalize_domain(current_heading), [])
            continue
        if current_heading:
            if not line.startswith("|"):
                heading_lines.setdefault(normalize_domain(current_heading), []).append(line)

        # Table row: | `domain` | description |
        if line.startswith("|") and line.endswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if len(cells) >= 2 and cells[0] and not set(cells[0]) <= {"-", ":"}:
                first = cells[0].strip("` ").split()[0] if cells[0].strip("` ") else ""
                if first.lower() not in {"domain", "name"} and re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", first):
                    ensure(first, cells[1].strip("` "))
            continue

        # Bullet forms.
        if line.startswith(("- ", "* ")):
            body = line[2:].strip()
            backtick = re.match(r"^`([^`]+)`\s*[—:-]?\s*(.*)$", body)
            if backtick:
                ensure(backtick.group(1), backtick.group(2))
                continue
            plain = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*[—:-]\s*(.+)$", body)
            if plain:
                ensure(plain.group(1), plain.group(2))
                continue

    for domain, lines in heading_lines.items():
        if lines:
            text_value = " ".join(line.lstrip("-* ").strip() for line in lines if not line.startswith(("- ", "* ")))
            if text_value:
                domains.setdefault(domain, {"description": "", "keywords": []})["description"] = text_value.strip()

    stopwords = {
        "the", "and", "for", "with", "that", "this", "from", "into", "your", "you",
        "are", "was", "were", "how", "what", "when", "where", "why", "not", "but",
        "can", "will", "use", "using", "used", "its", "their", "also", "more",
        "less", "over", "under", "about", "after", "before", "between", "through",
        "while", "without", "within", "each", "every", "one", "two", "all", "any",
        "only", "via", "per", "as", "at", "by", "in", "is", "it", "of", "on", "or",
        "to", "an", "a", "be", "do", "does", "if", "domain", "domains",
    }
    for info in domains.values():
        words = re.findall(r"[a-z0-9]+", (info.get("description") or "").casefold())
        unique: list[str] = []
        seen: set[str] = set()
        for word in words:
            if len(word) < 3 or word in stopwords or word in seen:
                continue
            seen.add(word)
            unique.append(word)
        info["keywords"] = unique
    return domains


def load_context_index(shared_dir: Path) -> dict[str, dict[str, Any]]:
    path = Path(shared_dir) / CONTEXT_INDEX_NAME
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    return parse_context_index(text)


def classify_domain(text: str, index: dict[str, dict[str, Any]], *, default: str = DEFAULT_DOMAIN) -> str:
    """Pick a domain by keyword score against ``shared/CONTEXT_INDEX.md``."""
    fallback = normalize_domain(default or DEFAULT_DOMAIN)
    if not index:
        return fallback
    haystack = (text or "").casefold()
    tokens = set(re.findall(r"[a-z0-9]+", haystack))
    best_domain = fallback
    best_score = 0
    for domain, info in index.items():
        score = 0
        if domain.casefold() in haystack:
            score += 5
        for part in domain.split("-"):
            if len(part) >= 3 and part in tokens:
                score += 2
        description = str(info.get("description") or "")
        if description and description.casefold() in haystack:
            score += 4
        for keyword in info.get("keywords") or []:
            if keyword in tokens:
                score += 1
        if score > best_score:
            best_score = score
            best_domain = normalize_domain(domain)
    return best_domain if best_score > 0 else fallback


# ---------------------------------------------------------------------------
# Inbox discovery
# ---------------------------------------------------------------------------


def _is_video(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in VIDEO_EXTS


def _is_image(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in IMAGE_EXTS


def _contains_image(directory: Path) -> bool:
    return any(_is_image(p) for p in directory.rglob("*") if not any(part.startswith(".") for part in p.relative_to(directory).parts))


def _video_files(directory: Path) -> list[Path]:
    return sorted(
        p for p in directory.rglob("*") if _is_video(p) and not any(part.startswith(".") for part in p.relative_to(directory).parts)
    )


def discover_inbox_items(inbox_dir: Path) -> list[dict[str, Any]]:
    """Find supported loose videos/images and image-bundle folders under inbox/."""
    root = Path(inbox_dir)
    if not root.is_dir():
        return []
    items: list[dict[str, Any]] = []

    def add(item_path: Path, kind: str, explicit_domain: str | None, root_inbox: Path) -> None:
        rel = item_path.relative_to(root_inbox).as_posix()
        items.append({
            "key": rel,
            "relative_path": rel,
            "path": item_path,
            "kind": kind,
            "explicit_domain": explicit_domain,
            "name": item_path.name,
        })

    def scan_top_folder(folder: Path, explicit_domain: str | None) -> None:
        for entry in sorted(folder.iterdir(), key=lambda p: p.name.casefold()):
            if entry.name.startswith("."):
                continue
            if entry.is_file():
                if _is_video(entry):
                    add(entry, "video", explicit_domain, root)
                elif _is_image(entry):
                    add(entry, "image", explicit_domain, root)
                continue
            if entry.is_dir():
                if _contains_image(entry):
                    add(entry, "bundle", explicit_domain, root)
                else:
                    for video in _video_files(entry):
                        add(video, "video", explicit_domain, root)

    for top in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
        if top.name.startswith("."):
            continue
        if top.is_file():
            if _is_video(top):
                add(top, "video", None, root)
            elif _is_image(top):
                add(top, "image", None, root)
            continue
        if not top.is_dir():
            continue
        if top.name == "unclassified":
            scan_top_folder(top, None)
        else:
            scan_top_folder(top, normalize_domain(top.name))

    # De-duplicate by key and sort deterministically.
    unique: dict[str, dict[str, Any]] = {}
    for item in items:
        unique.setdefault(item["key"], item)
    return [unique[key] for key in sorted(unique, key=str.casefold)]


# ---------------------------------------------------------------------------
# Hub layout / context index helpers
# ---------------------------------------------------------------------------


def ensure_hub_layout(request: InboxRequest, *, create_index: bool = True, domains: list[str] | None = None) -> dict[str, Path]:
    paths = {
        "inbox": request.inbox_path,
        "processed": request.processed_path,
        "domains": request.domains_path,
        "shared": request.shared_path,
        "work": request.work_path,
        "logs": request.work_path / LOGS_DIR_NAME,
    }
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    if request.state_path.parent:
        request.state_path.parent.mkdir(parents=True, exist_ok=True)
    index_path = request.shared_path / CONTEXT_INDEX_NAME
    if create_index and not index_path.exists():
        domains_list = [normalize_domain(name) for name in (domains or []) if str(name).strip()]
        if domains_list:
            lines = [
                "# Context Index",
                "",
                "Global routing map across domains. Add keywords per domain to improve auto-routing.",
                "",
                "## Domains",
                "",
            ]
            for domain in domains_list:
                lines.append(f"- `{domain}` — {domain.replace('-', ' ')} notes and captures.")
            lines.append("")
            index_path.write_text("\n".join(lines), encoding="utf-8")
        else:
            index_path.write_text(DEFAULT_CONTEXT_INDEX_TEMPLATE, encoding="utf-8")
    return {**paths, "context_index": index_path}


def init_hub(request: InboxRequest, *, domains: list[str] | None = None) -> dict[str, Any]:
    """Scaffold inbox/processed/domains/shared/work logs and starter context index."""
    paths = ensure_hub_layout(request, create_index=True, domains=domains)
    if not request.state_path.exists():
        save_state(request.state_path, empty_state())
    layout = {key: str(value) for key, value in paths.items()}
    layout["state_file"] = str(request.state_path)
    return {"root": str(request.root), "paths": layout}


# ---------------------------------------------------------------------------
# Extraction adapters (existing video/image/bundle pipelines)
# ---------------------------------------------------------------------------


def _read_prompt(path: Path, label: str) -> str:
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"{label} not found: {target}")
    return target.read_text(encoding="utf-8")


def _excluded_files(request: InboxRequest) -> list[str]:
    excluded = request.excluded_path
    if not excluded.is_dir():
        return []
    return sorted(p.name for p in excluded.iterdir() if p.is_file())


def _extract_inbox_video(
    item: dict[str, Any],
    request: InboxRequest,
    item_root: Path,
    emit: EventCallback,
    cancel_event: threading.Event | None,
) -> dict[str, Any]:
    language = request.output_language if request.output_language in SUPPORTED_LANGUAGES else "en"
    prompt = _read_prompt(request.prompt_path(request.video_prompt_file), "Video prompt file")
    result = process_video(
        video_path=item["path"],
        excluded_files=_excluded_files(request),
        work_root=item_root,
        output_root=item_root / "output",
        base_instructions=prompt,
        whisper_model=request.whisper_model,
        device=request.device,
        sample_fps=request.sample_fps,
        hash_threshold=request.hash_threshold,
        max_width=request.max_width,
        model=request.model,
        attach=request.attach,
        skip_prep=request.skip_prep,
        chunk_mode=request.chunk_mode,
        chunk_threshold_sec=request.chunk_threshold_sec,
        chunk_sec=request.chunk_sec,
        overlap_sec=request.overlap_sec,
        max_retries=request.max_retries,
        output_language=language,
        force_rechunk=request.force_rechunk,
        max_workers=request.max_workers,
        emit=emit,
        cancel_event=cancel_event,
        events_jsonl=False,
        quiet=request.quiet or request.events_jsonl,
    )
    work_dir = Path(result.get("storyboard_path", "")).parent if result.get("storyboard_path") else item_root / item["path"].stem
    storyboard_path = Path(result.get("storyboard_path") or (work_dir / "storyboard.json"))
    storyboard = json.loads(storyboard_path.read_text(encoding="utf-8"))
    moments = storyboard.get("moments") or []
    items = [
        normalized_item_from_moment(moment, source=item["path"].name, language=language)
        for moment in moments
    ]
    return {
        "kind": "video",
        "title": str(storyboard.get("video_title") or item["path"].stem),
        "items": items,
        "stem": item["path"].stem,
        "storyboard": storyboard,
        "frames_dir": Path(result.get("trajectory_path", "")).parent / "frames" if result.get("trajectory_path") else work_dir / "frames",
        "trajectory_path": result.get("trajectory_path"),
        "work_dir": str(work_dir),
        "staging_output": result.get("html_path"),
    }


def _extract_inbox_image(
    item: dict[str, Any],
    request: InboxRequest,
    item_root: Path,
    emit: EventCallback,
    cancel_event: threading.Event | None,
) -> dict[str, Any]:
    prompt = _read_prompt(request.prompt_path(request.image_prompt_file), "Image prompt file")
    record = make_image_record(item["path"])
    result = process_image_file(
        record,
        work_root=item_root,
        output_root=item_root / "output",
        base_instructions=prompt,
        output_language=request.output_language,
        model=request.model,
        attach=request.attach,
        max_width=request.max_width,
        max_retries=request.max_retries,
        force_rechunk=request.force_rechunk,
        filename_mode=request.filename_mode,
        slug_max_length=request.slug_max_length,
        emit=emit,
        events_jsonl=False,
        cancel_event=cancel_event,
        quiet=request.quiet or request.events_jsonl,
    )
    work_dir = Path(result["work_dir"])
    items_path = work_dir / "items.json"
    if not items_path.exists():
        items_path = Path(result.get("work_dir", "")) / "items.json"
    items = json.loads(items_path.read_text(encoding="utf-8")) if items_path.exists() else []
    return {
        "kind": "image",
        "title": str(result.get("note_title") or result.get("title") or item["path"].stem),
        "items": items,
        "trajectory_path": str(work_dir / "trajectory.json") if (work_dir / "trajectory.json").exists() else None,
        "work_dir": str(work_dir),
        "staging_output": result.get("md_path"),
    }


def _extract_inbox_bundle(
    item: dict[str, Any],
    request: InboxRequest,
    item_root: Path,
    emit: EventCallback,
    cancel_event: threading.Event | None,
) -> dict[str, Any]:
    image_instructions = _read_prompt(request.prompt_path(request.image_prompt_file), "Image prompt file")
    bundle_instructions = _read_prompt(request.prompt_path(request.bundle_prompt_file), "Bundle prompt file")
    result = run_bundle_pipeline(
        item["path"],
        bundle_name=item["path"].name,
        work_root=item_root,
        output_root=item_root / "output",
        image_instructions=image_instructions,
        bundle_instructions=bundle_instructions,
        output_language=request.output_language,
        model=request.model,
        attach=request.attach,
        max_width=request.max_width,
        hash_threshold=request.hash_threshold,
        max_retries=request.max_retries,
        force_rechunk=request.force_rechunk,
        filename_mode=request.filename_mode,
        slug_max_length=request.slug_max_length,
        max_workers=request.max_workers,
        emit=emit,
        events_jsonl=False,
        cancel_event=cancel_event,
        quiet=request.quiet or request.events_jsonl,
    )
    bundle_path = Path(result.get("bundle_json_path") or Path(result.get("work_dir", item_root)) / "bundle.json")
    bundle = json.loads(bundle_path.read_text(encoding="utf-8")) if bundle_path.exists() else {}
    items: list[dict[str, Any]] = []
    for raw in bundle.get("items") or []:
        if not isinstance(raw, dict):
            continue
        entry = dict(raw)
        entry.setdefault("kind", "bundle_item")
        entry.setdefault("title", item["path"].name)
        items.append(entry)
    return {
        "kind": "bundle",
        "title": str(bundle.get("title") or item["path"].name),
        "items": items,
        "trajectory_path": result.get("trajectory_path"),
        "work_dir": result.get("work_dir"),
        "staging_output": result.get("md_path"),
    }


def _extract_item(
    item: dict[str, Any],
    request: InboxRequest,
    item_root: Path,
    emit: EventCallback,
    cancel_event: threading.Event | None,
) -> dict[str, Any]:
    kind = item["kind"]
    if kind == "video":
        return _extract_inbox_video(item, request, item_root, emit, cancel_event)
    if kind == "image":
        return _extract_inbox_image(item, request, item_root, emit, cancel_event)
    if kind == "bundle":
        return _extract_inbox_bundle(item, request, item_root, emit, cancel_event)
    raise ValueError(f"Unsupported inbox item kind: {kind!r}")


# ---------------------------------------------------------------------------
# Archiving
# ---------------------------------------------------------------------------


def _relative_tail(item: dict[str, Any]) -> list[str]:
    parts = list(Path(item["relative_path"]).parts)
    if len(parts) <= 1:
        return parts or [item["name"]]
    if parts[0] in EXPLICIT_DOMAIN_SKIP or (item.get("explicit_domain") and normalize_domain(parts[0]) == item.get("explicit_domain")):
        return parts[1:]
    return parts[1:]


def plan_archive_path(request: InboxRequest, item: dict[str, Any], domain: str, digest: str) -> Path:
    """Compute the collision-safe processed/ destination for an inbox item."""
    tail = _relative_tail(item)
    dest = request.processed_path / normalize_domain(domain)
    for part in tail:
        dest = dest / part
    source = Path(item["path"])
    if not dest.exists():
        return dest
    try:
        same = item_sha256(dest) == digest
    except OSError:
        same = False
    if same:
        return dest
    index = 1
    while True:
        suffix = f"-{digest[:8]}" if index == 1 else f"-{digest[:8]}-{index}"
        if dest.is_dir() or source.is_dir():
            candidate = dest.with_name(dest.name + suffix)
        else:
            candidate = dest.with_name(f"{dest.stem}{suffix}{dest.suffix}")
        if not candidate.exists():
            return candidate
        try:
            if item_sha256(candidate) == digest:
                return candidate
        except OSError:
            pass
        index += 1


def move_to_archive(source: Path, dest: Path, digest: str) -> Path:
    """Move an inbox file/folder to its processed destination without deleting raw data."""
    source = Path(source)
    dest = Path(dest)
    if not source.exists():
        return dest
    if dest.exists():
        try:
            same = item_sha256(dest) == digest
        except OSError:
            same = False
        if same:
            # The raw input is already archived byte-for-byte; remove only the duplicate inbox copy.
            if source.is_dir():
                shutil.rmtree(source)
            else:
                source.unlink()
            return dest
        # Defensive unique suffix if a race created the destination.
        base = dest
        index = 2
        while dest.exists():
            suffix = f"-{digest[:8]}-{index}"
            dest = base.with_name(base.name + suffix) if (base.is_dir() or source.is_dir()) else base.with_name(f"{base.stem}{suffix}{base.suffix}")
            index += 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(dest))
    return dest


# ---------------------------------------------------------------------------
# Wiki/storyboard writing
# ---------------------------------------------------------------------------


def _storyboard_filename(extraction: dict[str, Any]) -> str:
    stem = str(extraction.get("stem") or "storyboard").strip() or "storyboard"
    return f"{stem}.html"


def write_domain_storyboard(
    request: InboxRequest,
    domain: str,
    extraction: dict[str, Any],
    wiki_notes: Iterable[dict[str, Any]],
) -> tuple[Path, list[dict[str, Any]]]:
    """Copy frames + render companion HTML storyboard + inject wiki backlinks."""
    domain_name = normalize_domain(domain)
    storyboards_dir = request.domains_path / domain_name / "storyboards"
    storyboards_dir.mkdir(parents=True, exist_ok=True)
    stem = str(extraction.get("stem") or "storyboard")
    filename = _storyboard_filename(extraction)
    storyboard_path = storyboards_dir / filename

    frames_dir = extraction.get("frames_dir")
    if frames_dir and Path(frames_dir).is_dir():
        assets_dir = storyboards_dir / "assets" / stem
        assets_dir.mkdir(parents=True, exist_ok=True)
        # Remove stale generated frame images before copying the current set.
        for old in assets_dir.glob("frame_*.jpg"):
            try:
                old.unlink()
            except OSError:
                pass
        for source_frame in sorted(Path(frames_dir).glob("*")):
            if source_frame.is_file():
                shutil.copy2(source_frame, assets_dir / source_frame.name)

    storyboard = extraction.get("storyboard")
    if isinstance(storyboard, dict):
        language = request.output_language if request.output_language in SUPPORTED_LANGUAGES else "en"
        markup = render_storyboard_html(storyboard, frames_rel_prefix=f"assets/{stem}", output_language=language)
        storyboard_path.write_text(markup, encoding="utf-8")
    elif extraction.get("staging_output") and Path(extraction["staging_output"]).is_file():
        storyboard_path.write_text(Path(extraction["staging_output"]).read_text(encoding="utf-8"), encoding="utf-8")

    note_records = list(wiki_notes)
    if storyboard_path.is_file():
        inject_storyboard_wiki_links(storyboard_path, note_records)
    return storyboard_path, note_records


def _note_source_label(
    item: dict[str, Any],
    extraction_item: dict[str, Any],
    processed_label: str,
) -> str:
    refs = extraction_item.get("source_refs")
    if isinstance(refs, list) and refs:
        return f"{processed_label} (sources: {', '.join(str(ref) for ref in refs)})"
    return processed_label


def _copy_trajectory(logs_dir: Path, extraction: dict[str, Any]) -> str | None:
    source = extraction.get("trajectory_path")
    if not source:
        work_dir = extraction.get("work_dir")
        if work_dir:
            candidate = Path(work_dir) / "trajectory.json"
            if candidate.exists():
                source = str(candidate)
    if not source or not Path(source).is_file():
        return None
    target = logs_dir / "trajectory.json"
    try:
        shutil.copy2(Path(source), target)
    except OSError:
        return None
    return str(target)


# ---------------------------------------------------------------------------
# Main processor
# ---------------------------------------------------------------------------


@contextmanager
def _inbox_run_lock(work_path: Path) -> Iterator[Path]:
    work_path = Path(work_path)
    work_path.mkdir(parents=True, exist_ok=True)
    lock_path = work_path / "_inbox.lock"
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise FatalError(
            f"Another inbox run is already active for {work_path} (lock: {lock_path}). "
            "Wait for it to finish, or remove the stale lock if no run is active."
        ) from exc
    try:
        os.write(fd, f"{os.getpid()} {now_iso()}\n".encode("utf-8"))
    finally:
        os.close(fd)
    try:
        yield lock_path
    finally:
        try:
            lock_path.unlink()
        except OSError:
            pass


def process_inbox(
    request: InboxRequest,
    *,
    items: list[dict[str, Any]] | None = None,
    emit: EventCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run one idempotent inbox pass under an exclusive work-dir lock.

    ``items`` lets a caller process explicit files/folders (for example the TUI
    file picker) without copying them into ``inbox/``. Each item must provide
    the fields returned by :func:`discover_inbox_items`: ``key``,
    ``relative_path``, ``path``, ``kind``, ``explicit_domain`` and ``name``.
    When omitted, items are discovered under ``request.inbox_path``.
    """
    with _inbox_run_lock(request.work_path):
        return _process_inbox(request, items=items, emit=emit, cancel_event=cancel_event)


def _process_inbox(
    request: InboxRequest,
    *,
    items: list[dict[str, Any]] | None = None,
    emit: EventCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run one idempotent inbox pass and return a structured summary."""
    reporter = Reporter(emit=emit, jsonl=request.events_jsonl, quiet=request.quiet)
    request.work_path.mkdir(parents=True, exist_ok=True)
    (request.work_path / LOGS_DIR_NAME).mkdir(parents=True, exist_ok=True)
    ensure_hub_layout(request, create_index=True)

    state = load_state(request.state_path)
    index = load_context_index(request.shared_path)
    wiki = WikiStore(request.domains_path, moc_min_notes=request.moc_min_notes)

    candidate_items = list(items) if items is not None else discover_inbox_items(request.inbox_path)
    items = candidate_items
    reporter.log(
        f"[inbox] Found {len(items)} candidate item(s) under {request.inbox_path}",
        event="inbox_scan_completed",
        count=len(items),
        inbox=str(request.inbox_path),
    )
    summary: dict[str, Any] = {
        "inbox_dir": str(request.inbox_path),
        "output_path": str(request.domains_path),
        "processed": 0,
        "skipped": 0,
        "planned": 0,
        "failed": 0,
        "archived": 0,
        "wiki_notes": 0,
        "items": [],
        "domains": {},
        "context": [],
        "errors": [],
    }
    touched_domains: set[str] = set()
    started_dt = datetime.now().astimezone()

    try:
        for item in items:
            check_cancelled(cancel_event, f"before inbox item {item['key']}")
            path = Path(item["path"])
            if not path.exists():
                continue
            digest = item_sha256(path)
            key = state_item_key(item["kind"], digest)
            prior = state["items"].get(key)
            if prior is None:
                legacy = state["items"].get(item["key"])
                if isinstance(legacy, dict) and legacy.get("sha256") == digest:
                    prior = legacy
            if (
                not request.force
                and isinstance(prior, dict)
                and prior.get("sha256") == digest
                and prior.get("status") == "completed"
            ):
                # Already completed with identical content: do not re-extract or duplicate notes.
                archived_path = None
                if request.archive and path.exists() and not request.dry_run:
                    prior_domain = normalize_domain(str(prior.get("domain") or request.default_domain))
                    planned = plan_archive_path(request, item, prior_domain, digest)
                    try:
                        archived_path = move_to_archive(path, planned, digest)
                        summary["archived"] += 1
                    except OSError:
                        archived_path = None
                summary["skipped"] += 1
                summary["items"].append({
                    "key": item["key"], "kind": item["kind"], "sha256": digest,
                    "status": "skipped", "domain": prior.get("domain"),
                })
                reporter.log(
                    f"[inbox] Skipped unchanged {item['key']}",
                    event="inbox_item_skipped",
                    item=item["key"],
                    kind=item["kind"],
                    reason="unchanged",
                    sha256=digest,
                    archived=str(archived_path) if archived_path else None,
                )
                continue

            if request.dry_run:
                summary["planned"] += 1
                summary["items"].append({
                    "key": item["key"], "kind": item["kind"], "sha256": digest,
                    "status": "planned", "domain": item.get("explicit_domain"),
                })
                reporter.log(
                    f"[inbox] Would process {item['kind']} {item['key']}",
                    event="inbox_item_planned",
                    item=item["key"],
                    kind=item["kind"],
                    sha256=digest,
                    domain=item.get("explicit_domain"),
                )
                continue

            item_slug = make_item_slug(item["key"])
            logs_dir = inbox_logs_dir(request.work_path, item["kind"], item_slug)
            logs_dir.mkdir(parents=True, exist_ok=True)
            events_path = logs_dir / "events.jsonl"
            events_path.write_text("", encoding="utf-8")
            run_record: dict[str, Any] = {
                "item": item["key"],
                "kind": item["kind"],
                "sha256": digest,
                "started_at": now_iso(),
                "status": "running",
                "domain": None,
                "routed_by": None,
                "processed_path": None,
                "wiki_notes": [],
                "storyboard": None,
                "trajectory_path": None,
                "error": None,
            }

            def item_emit(event: dict[str, Any], *, _events_path: Path = events_path, _key: str = item["key"]) -> None:
                payload = {**event, "item": _key}
                try:
                    with _events_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
                except OSError:
                    pass
                if hasattr(reporter, "forward"):
                    reporter.forward(payload)
                elif emit is not None:
                    emit(payload)

            reporter.log(
                f"[inbox] Processing {item['kind']} {item['key']}...",
                event="inbox_item_started",
                item=item["key"],
                kind=item["kind"],
                sha256=digest,
            )
            try:
                extraction = _extract_item(item, request, logs_dir / "run", item_emit, cancel_event)
                _copy_trajectory(logs_dir, extraction)
                run_record["trajectory_path"] = _display_path(logs_dir / "trajectory.json", request.root) if (logs_dir / "trajectory.json").exists() else None

                explicit_domain = item.get("explicit_domain")
                if explicit_domain:
                    domain = normalize_domain(str(explicit_domain))
                    routed_by = "explicit"
                else:
                    routing_text_parts = [item["key"], str(extraction.get("title") or "")]
                    for extracted_item in extraction.get("items") or []:
                        routing_text_parts.extend([
                            str(extracted_item.get("title") or ""),
                            str(extracted_item.get("summary") or ""),
                            " ".join(str(tag) for tag in (extracted_item.get("tags") or [])),
                        ])
                    domain = classify_domain(
                        " ".join(routing_text_parts),
                        index,
                        default=request.default_domain,
                    )
                    routed_by = "auto" if domain != normalize_domain(request.default_domain) else "fallback"
                    reporter.log(
                        f"[inbox] Routed {item['key']} -> {domain} ({routed_by})",
                        event="inbox_domain_routed",
                        item=item["key"],
                        domain=domain,
                        routed_by=routed_by,
                    )
                run_record["domain"] = domain
                run_record["routed_by"] = routed_by

                planned_dest = None
                if request.archive:
                    planned_dest = plan_archive_path(request, item, domain, digest)
                    processed_label = _display_path(planned_dest, request.root)
                else:
                    processed_label = _display_path(path, request.root)

                if extraction["kind"] == "video":
                    storyboard_files = [_storyboard_filename(extraction)]
                else:
                    storyboard_files = []

                note_records: list[dict[str, Any]] = []
                if extraction["kind"] == "video":
                    storyboard_dict = extraction.get("storyboard") if isinstance(extraction.get("storyboard"), dict) else {}
                    title = str(storyboard_dict.get("video_title") or extraction.get("title") or Path(item["path"]).stem).strip()
                    body_markdown = render_storyboard_markdown(storyboard_dict, output_language=request.output_language)
                    note = wiki.upsert_storyboard_note(
                        domain,
                        title=title,
                        body=body_markdown,
                        summary=str(storyboard_dict.get("overall_summary") or ""),
                        category="Concept",
                        sources=[processed_label],
                        storyboards=storyboard_files,
                    )
                    note_records.append(note)
                    touched_domains.add(domain)
                    summary["wiki_notes"] += 1
                    run_record["wiki_notes"].append(note["title"])
                    reporter.log(
                        f"[wiki] {note['action']} storyboard note '{note['title']}' in {domain}",
                        event="wiki_note_written",
                        item=item["key"],
                        domain=domain,
                        title=note["title"],
                        action=note["action"],
                        path=_display_path(Path(note["path"]), request.root),
                    )
                else:
                    for extracted_item in extraction.get("items") or []:
                        if not isinstance(extracted_item, dict):
                            continue
                        title = str(extracted_item.get("title") or "").strip()
                        if not title:
                            continue
                        summary_text = str(extracted_item.get("summary") or "").strip()
                        category = str(extracted_item.get("category") or "Concept")
                        key_points = extracted_item.get("sub_points") or []
                        tags = extracted_item.get("tags") or []
                        source_label = _note_source_label(item, extracted_item, processed_label)
                        note = wiki.upsert_note(
                            domain,
                            title=title,
                            summary=summary_text,
                            category=category,
                            key_points=key_points,
                            tags=tags,
                            sources=[source_label],
                            storyboards=storyboard_files,
                        )
                        note_records.append(note)
                        touched_domains.add(domain)
                        summary["wiki_notes"] += 1
                        run_record["wiki_notes"].append(note["title"])
                        reporter.log(
                            f"[wiki] {note['action']} note '{note['title']}' in {domain}",
                            event="wiki_note_written",
                            item=item["key"],
                            domain=domain,
                            title=note["title"],
                            action=note["action"],
                            path=_display_path(Path(note["path"]), request.root),
                        )

                if extraction["kind"] == "video":
                    storyboard_path, _ = write_domain_storyboard(request, domain, extraction, note_records)
                    run_record["storyboard"] = _display_path(storyboard_path, request.root)
                    reporter.log(
                        f"[wiki] Storyboard linked: {storyboard_path.name} ({len(note_records)} note(s))",
                        event="wiki_storyboard_linked",
                        item=item["key"],
                        domain=domain,
                        storyboard=_display_path(storyboard_path, request.root),
                        notes=len(note_records),
                    )

                final_processed = None
                if request.archive and planned_dest is not None:
                    final_processed = move_to_archive(path, planned_dest, digest)
                    summary["archived"] += 1
                    run_record["processed_path"] = _display_path(final_processed, request.root)

                state["items"][key] = {
                    "key": key,
                    "source_path": item["key"],
                    "sha256": digest,
                    "kind": item["kind"],
                    "domain": domain,
                    "routed_by": routed_by,
                    "status": "completed",
                    "processed_path": run_record["processed_path"],
                    "wiki_notes": list(run_record["wiki_notes"]),
                    "storyboard": run_record["storyboard"],
                    "run_log": _display_path(logs_dir / "run.json", request.root),
                    "trajectory_path": run_record["trajectory_path"],
                    "processed_at": now_iso(),
                }
                save_state(request.state_path, state)
                run_record["status"] = "completed"
                run_record["finished_at"] = now_iso()
                _write_json(logs_dir / "run.json", run_record)
                summary["processed"] += 1
                summary["items"].append({
                    "key": item["key"], "kind": item["kind"], "sha256": digest,
                    "status": "completed", "domain": domain, "routed_by": routed_by,
                    "notes": list(run_record["wiki_notes"]),
                    "processed_path": run_record["processed_path"],
                    "storyboard": run_record["storyboard"],
                })
                reporter.log(
                    f"[inbox] Completed {item['key']} -> {domain} ({len(run_record['wiki_notes'])} note(s))",
                    event="inbox_item_completed",
                    item=item["key"],
                    kind=item["kind"],
                    domain=domain,
                    routed_by=routed_by,
                    notes=len(run_record["wiki_notes"]),
                    processed_path=run_record["processed_path"],
                    storyboard=run_record["storyboard"],
                )
            except PipelineCancelled:
                run_record["status"] = "cancelled"
                run_record["finished_at"] = now_iso()
                _write_json(logs_dir / "run.json", run_record)
                raise
            except Exception as exc:
                run_record["status"] = "failed"
                run_record["finished_at"] = now_iso()
                run_record["error"] = str(exc)
                _write_json(logs_dir / "run.json", run_record)
                summary["failed"] += 1
                summary["errors"].append({"item": item["key"], "error": str(exc)})
                summary["items"].append({
                    "key": item["key"], "kind": item["kind"], "sha256": digest,
                    "status": "failed", "error": str(exc),
                })
                reporter.log(
                    f"[inbox] Failed {item['key']}: {exc}",
                    event="inbox_item_failed",
                    item=item["key"],
                    kind=item["kind"],
                    error=str(exc),
                )
                continue

        # Rebuild wikilinks and MOC indexes once per touched domain.
        for domain in sorted(touched_domains):
            sync = wiki.sync(domain)
            summary["domains"][domain] = sync
            reporter.log(
                f"[wiki] Synced {domain}: {sync['links'].get('links', 0)} link(s), "
                f"{len(sync['mocs'].get('mocs', []))} MOC note(s).",
                event="wiki_synced",
                domain=domain,
                links=sync["links"].get("links", 0),
                links_updated=sync["links"].get("updated", 0),
                mocs=sync["mocs"].get("mocs", []),
                mocs_updated=sync["mocs"].get("updated", 0),
            )
        if not request.dry_run:
            from pipeline import context as context_core

            context_summaries = context_core.sync_domains(
                request.domains_path,
                max_context_lines=context_core.DEFAULT_MAX_CONTEXT_LINES,
            )
            summary["context"] = context_summaries
            for ctx in context_summaries:
                reporter.event(
                    "context_synced",
                    domain=ctx["domain"],
                    context_path=ctx["context_path"],
                    context_action=ctx["context_action"],
                    context_lines=ctx["context_lines"],
                    memory_action=ctx["memory_action"],
                    memory_baseline=ctx["memory"]["baseline"],
                    memory_experiments=ctx["memory"]["experiments"],
                    memory_ruled_out=ctx["memory"]["ruled_out"],
                    active_skills=ctx["active_skills"],
                    staged_skills=ctx["staged_skills"],
                )
    except PipelineCancelled:
        save_state(request.state_path, state)
        reporter.event("inbox_cancelled", reason="cancelled")
        raise
    except Exception as exc:
        save_state(request.state_path, state)
        reporter.event("inbox_failed", error=str(exc))
        raise

    save_state(request.state_path, state)
    summary["duration_sec"] = round((datetime.now().astimezone() - started_dt).total_seconds(), 2)
    reporter.log(
        f"[inbox] Done: processed={summary['processed']}, skipped={summary['skipped']}, "
        f"failed={summary['failed']}, archived={summary['archived']}, notes={summary['wiki_notes']}",
        event="inbox_run_completed",
        processed=summary["processed"],
        skipped=summary["skipped"],
        planned=summary["planned"],
        failed=summary["failed"],
        archived=summary["archived"],
        wiki_notes=summary["wiki_notes"],
        domains=list(summary["domains"].keys()),
    )
    return summary


__all__ = [
    "CONTEXT_INDEX_NAME",
    "DEFAULT_CONTEXT_INDEX_TEMPLATE",
    "DEFAULT_DOMAIN",
    "InboxRequest",
    "STATE_VERSION",
    "classify_domain",
    "discover_inbox_items",
    "empty_state",
    "ensure_hub_layout",
    "file_sha256",
    "init_hub",
    "item_sha256",
    "load_context_index",
    "load_state",
    "make_item_slug",
    "move_to_archive",
    "parse_context_index",
    "plan_archive_path",
    "process_inbox",
    "save_state",
    "write_domain_storyboard",
]
