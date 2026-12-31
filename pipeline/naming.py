"""Content-based output filename allocation for image notes and bundle guides.

Work/cache directories stay keyed by source identity; only final delivered files
in `--output-dir` use content slugs. An index at `work/_outputs.json` records
which source owns each output filename so collisions are deterministic and
previously generated files can be cleaned up safely when titles change.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any

OUTPUT_INDEX_NAME = "_outputs.json"
OUTPUT_INDEX_VERSION = 1
FILENAME_MODES = ("content", "source")
DEFAULT_SLUG_MAX_LENGTH = 80
_OUTPUT_NAMER_LOCK = threading.RLock()


def output_lock() -> threading.RLock:
    """Serializes allocate → write → commit across concurrent workers."""
    return _OUTPUT_NAMER_LOCK

_WINDOWS_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def slugify_title(title: str, *, fallback: str = "note", max_length: int = DEFAULT_SLUG_MAX_LENGTH) -> str:
    """Create a lowercase ASCII hyphenated slug suitable for Windows/macOS/Linux filenames."""
    limit = max(1, int(max_length))
    raw = "" if title is None else str(title).strip()
    if not raw:
        raw = "" if fallback is None else str(fallback).strip()

    normalized = unicodedata.normalize("NFKD", raw)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")

    if not slug and raw:
        # Fallback for titles made only of non-Latin characters/symbols.
        fallback_text = unicodedata.normalize("NFKD", str(fallback or "note")).encode("ascii", "ignore").decode("ascii").lower()
        slug = re.sub(r"[^a-z0-9]+", "-", fallback_text).strip("-")
    if not slug:
        slug = "note"

    if len(slug) > limit:
        cut = slug[:limit]
        if slug[limit] != "-" and "-" in cut:
            trimmed = cut.rsplit("-", 1)[0].strip("-")
            if trimmed:
                cut = trimmed
        slug = cut.strip("-")[:limit] or "note"

    if slug in _WINDOWS_RESERVED_NAMES or slug.split(".")[0] in _WINDOWS_RESERVED_NAMES:
        slug = f"note-{slug}"[:limit].rstrip("-") or "note"
    return slug


class OutputNamer:
    """Allocate and record content- or source-named output files under output_root."""

    def __init__(
        self,
        work_root: Path,
        output_root: Path,
        *,
        mode: str = "content",
        max_length: int = DEFAULT_SLUG_MAX_LENGTH,
    ):
        self.work_root = Path(work_root)
        self.output_root = Path(output_root)
        self.mode = mode if mode in FILENAME_MODES else "content"
        self.max_length = max(1, int(max_length))
        self.index_path = self.work_root / OUTPUT_INDEX_NAME
        self.entries: dict[str, dict[str, Any]] = self._load()

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, dict):
            return {}
        return {str(key): value for key, value in entries.items() if isinstance(value, dict)}

    def _save(self, entries: dict[str, dict[str, Any]]) -> None:
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": OUTPUT_INDEX_VERSION,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "entries": entries,
        }
        tmp = self.index_path.with_name(self.index_path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.index_path)

    def _output_key(self) -> str:
        try:
            return Path(os.path.relpath(self.output_root.resolve(), self.work_root.resolve())).as_posix()
        except (OSError, ValueError):
            return self.output_root.resolve().as_posix()

    def _matches_output_root(self, entry: dict[str, Any], output_key: str) -> bool:
        stored = str(entry.get("output_root") or "")
        if stored == output_key:
            return True
        try:
            candidate = Path(stored)
            if candidate.is_absolute():
                return candidate.resolve() == self.output_root.resolve()
            back = Path(os.path.relpath((self.work_root / candidate).resolve(), self.work_root.resolve())).as_posix()
            return back == output_key
        except (OSError, ValueError):
            return False

    def _owners(self, entries: dict[str, dict[str, Any]], output_key: str) -> dict[str, str]:
        owners: dict[str, str] = {}
        for key, entry in entries.items():
            if not self._matches_output_root(entry, output_key):
                continue
            filename = entry.get("filename")
            if isinstance(filename, str) and filename:
                owners[filename.lower()] = key
        return owners

    def allocate(self, *, source_key: str, title: str, fallback_stem: str) -> str:
        """Return a safe `.md` filename for this source without touching disk."""
        source_key = str(source_key)
        output_key = self._output_key()
        entries = self._load()
        self.entries = entries
        owners = self._owners(entries, output_key)
        old_entry = entries.get(source_key)
        old_name = ""
        if isinstance(old_entry, dict) and self._matches_output_root(old_entry, output_key):
            old_name = str(old_entry.get("filename") or "")
        old_lower = old_name.lower()

        if self.mode == "source":
            raw = str(fallback_stem or "").strip() or "note"
            base = raw
        else:
            base = slugify_title(title, fallback=fallback_stem, max_length=self.max_length)

        for index in range(1, 10000):
            stem = base if index == 1 else f"{base}-{index}"
            filename = f"{stem}.md"
            lower = filename.lower()
            owner = owners.get(lower)
            if owner is not None and owner != source_key:
                continue
            if old_lower and old_lower == lower:
                return filename
            if self.mode == "content" and (self.output_root / filename).exists():
                # Unindexed existing file: never clobber it in content mode.
                continue
            return filename
        raise RuntimeError(f"Could not allocate an output filename for {title!r} (base {base!r}).")

    def commit(
        self,
        *,
        source_key: str,
        filename: str,
        title: str,
        kind: str,
        markdown: str,
    ) -> dict[str, Any]:
        """Record ownership/hash after writing `output_root/filename`; clean up stale generated files."""
        source_key = str(source_key)
        output_key = self._output_key()
        entries = self._load()
        previous = entries.get(source_key)
        cleanup: dict[str, Any] = {
            "previous_filename": None,
            "removed_previous": False,
            "kept_modified_previous": False,
        }
        if isinstance(previous, dict) and self._matches_output_root(previous, output_key):
            prev_filename = str(previous.get("filename") or "")
            if prev_filename:
                cleanup["previous_filename"] = prev_filename
            if prev_filename and prev_filename.lower() != filename.lower():
                old_path = self.output_root / prev_filename
                if old_path.exists():
                    prev_sha = str(previous.get("sha256") or "")
                    try:
                        old_sha = hashlib.sha256(old_path.read_bytes()).hexdigest()
                    except OSError:
                        old_sha = ""
                    if prev_sha and old_sha == prev_sha:
                        try:
                            old_path.unlink()
                            cleanup["removed_previous"] = True
                        except OSError:
                            cleanup["kept_modified_previous"] = True
                    else:
                        # Do not delete a file the user edited.
                        cleanup["kept_modified_previous"] = True

        # Hash the actual on-disk bytes so Windows CRLF conversion does not invalidate cleanup checks.
        try:
            digest = hashlib.sha256((self.output_root / filename).read_bytes()).hexdigest()
        except OSError:
            digest = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
        entries[source_key] = {
            "filename": filename,
            "output_root": output_key,
            "title": title,
            "kind": kind,
            "sha256": digest,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        self.entries = entries
        self._save(entries)
        return cleanup


__all__ = [
    "DEFAULT_SLUG_MAX_LENGTH",
    "FILENAME_MODES",
    "OUTPUT_INDEX_NAME",
    "OUTPUT_INDEX_VERSION",
    "OutputNamer",
    "output_lock",
    "slugify_title",
]
