"""Screenshot / image extraction pipeline (M2).

Provides discovery, metadata (EXIF -> captured_at), resize cache, perceptual-hash
dedupe, cached per-image OpenCode extraction into normalized `image_note` items,
and standalone Markdown note generation.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import imagehash
from PIL import Image, ImageOps

from pipeline import PIPELINE_VERSION
from pipeline.config import DEFAULT_MAX_WORKERS
from pipeline.errors import (
    FatalError,
    PipelineCancelled,
    ValidationRepairError,
    check_cancelled,
    is_retryable,
)
from pipeline.events import EventCallback, Reporter
from pipeline.naming import DEFAULT_SLUG_MAX_LENGTH, OutputNamer, output_lock
from pipeline.opencode import extract_json_object, invoke_opencode
from pipeline.parallel import run_ordered
from pipeline.workspace import image_work_dir
from pipeline.prompts import build_image_agent_prompt
from pipeline.render_md import render_image_markdown, render_note_trajectory_md
from pipeline.schema import NORMALIZED_SCHEMA_VERSION, SUPPORTED_LANGUAGES, normalize_item

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
IMAGE_CACHE_VERSION = 1

EXIF_DATETIME_ORIGINAL = 36867
EXIF_DATETIME = 306


def is_image_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in IMAGE_EXTS


def list_images(inputs_dir: Path, recursive: bool = False) -> list[Path]:
    root = Path(inputs_dir)
    if not root.is_dir():
        return []
    iterator = root.rglob("*") if recursive else root.iterdir()
    files = [p for p in iterator if is_image_file(p)]
    return sorted(files, key=lambda p: p.relative_to(root).as_posix().lower())


def _parse_exif_datetime(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\x00", "").strip()
    if not text:
        return None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.isoformat(timespec="seconds")
        except ValueError:
            continue
    return None


def captured_at_for_image(path: Path) -> str:
    """Use EXIF DateTimeOriginal/DateTime when present, else fall back to file mtime."""
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            for tag in (EXIF_DATETIME_ORIGINAL, EXIF_DATETIME):
                parsed = _parse_exif_datetime(exif.get(tag))
                if parsed:
                    return parsed
    except Exception:
        pass
    try:
        mtime = path.stat().st_mtime
        return datetime.fromtimestamp(mtime).isoformat(timespec="seconds")
    except OSError:
        return ""


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def make_image_record(image_path: Path, source_root: Path | None = None) -> dict[str, Any]:
    path = Path(image_path)
    resolved = path.resolve()
    source = path.name
    if source_root is not None:
        try:
            source = resolved.relative_to(Path(source_root).resolve()).as_posix()
        except ValueError:
            source = path.name
    with Image.open(resolved) as im:
        width, height = im.size
        phash = str(imagehash.phash(im.convert("RGB")))
    return {
        "path": str(resolved),
        "source": source,
        "captured_at": captured_at_for_image(resolved),
        "phash": phash,
        "file_sha256": file_sha256(resolved),
        "width": width,
        "height": height,
    }


def image_slug(record: dict[str, Any]) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(str(record["source"])).stem).strip("-._") or "image"
    digest = hashlib.sha256(str(record["source"]).encode("utf-8")).hexdigest()[:8]
    return f"{stem[:60].lower()}-{digest}"


def output_stem_for_source(source: str) -> str:
    """Output/work stem for standalone images; nested relative sources get a flattened prefix."""
    path = Path(str(source).replace("\\", "/"))
    parts = [part for part in path.parts if part not in ("", ".")]
    if not parts:
        return "image"
    stem = path.stem or parts[-1]
    if len(parts) > 1:
        return "__".join(parts[:-1] + [stem])
    return stem


def dedupe_image_records(
    records: list[dict[str, Any]],
    threshold: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Keep first image of each near-duplicate cluster using pHash Hamming distance."""
    kept: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    kept_hashes: list[tuple[dict[str, Any], imagehash.ImageHash]] = []
    limit = max(0, int(threshold))
    for record in records:
        h = imagehash.hex_to_hash(str(record["phash"]))
        match: tuple[dict[str, Any], int] | None = None
        for prior, prior_hash in kept_hashes:
            distance = int(h - prior_hash)
            if distance < limit:
                match = (prior, distance)
                break
        if match is not None:
            prior, distance = match
            duplicate = dict(record)
            duplicate["duplicate_of"] = prior["source"]
            duplicate["phash_distance"] = distance
            duplicates.append(duplicate)
        else:
            kept.append(record)
            kept_hashes.append((record, h))
    return kept, duplicates


def prepare_image_copy(source: Path, dest_path: Path, max_width: int = 1280, quality: int = 88) -> dict[str, Any]:
    """Create an orientation-corrected, downscaled JPEG working copy; original stays untouched."""
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as im:
        original_width, original_height = im.size
        transposed = ImageOps.exif_transpose(im)
        if transposed.mode in ("RGBA", "LA") or "transparency" in transposed.info:
            rgba = transposed.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[-1])
            rgb = background
        else:
            rgb = transposed.convert("RGB")
        if max_width > 0 and rgb.width > max_width:
            new_height = max(1, round(rgb.height * max_width / rgb.width))
            rgb = rgb.resize((max_width, new_height), Image.Resampling.LANCZOS)
        rgb.save(dest_path, format="JPEG", quality=quality, optimize=True)
        return {
            "path": str(dest_path),
            "width": rgb.width,
            "height": rgb.height,
            "original_width": original_width,
            "original_height": original_height,
        }


def _clean_string_list(value: object) -> list[str]:
    if value is None:
        return []
    entries = value if isinstance(value, list) else [value]
    out: list[str] = []
    for entry in entries:
        text = "" if entry is None else str(entry).strip()
        if text:
            out.append(text)
    return out


def validate_image_response(
    parsed: dict[str, Any],
    *,
    source: str,
    captured_at: str,
    output_language: str = "en",
    asset: str | None = None,
) -> dict[str, Any]:
    """Validate/normalize an OpenCode image extraction response into image_note items."""
    if not isinstance(parsed, dict):
        raise ValueError("Image extraction response must be a JSON object.")

    raw_items = parsed.get("items")
    if raw_items is None and any(key in parsed for key in ("title", "summary", "category")):
        raw_items = [parsed]
    if raw_items is None:
        raise ValueError("Missing top-level 'items' list in image JSON output.")
    if not isinstance(raw_items, list):
        raise ValueError("'items' must be a list in image JSON output.")

    language = output_language if output_language in SUPPORTED_LANGUAGES else "en"
    items: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_items, start=1):
        if not isinstance(raw, dict):
            continue
        try:
            item = normalize_item({
                "schema_version": NORMALIZED_SCHEMA_VERSION,
                "kind": "image_note",
                "source": source,
                "category": raw.get("category"),
                "title": raw.get("title"),
                "summary": raw.get("summary", raw.get("speech_summary", "")),
                "sub_points": raw.get("sub_points", raw.get("key_points", [])),
                "timestamp": None,
                "seconds": None,
                "captured_at": captured_at,
                "asset": asset or source,
                "transcript_excerpt": "",
                "selection_rationale": raw.get("selection_rationale", raw.get("rationale", "")),
                "language": language,
                "tags": raw.get("tags", []),
            })
        except ValueError as exc:
            raise ValueError(f"Item #{index}: {exc}") from exc
        items.append(item)

    raw_traj = parsed.get("trajectory") if isinstance(parsed.get("trajectory"), dict) else {}
    trajectory = {
        "sources_used": _clean_string_list(raw_traj.get("sources_used")) or [f"image ({source})"],
        "sources_ignored": _clean_string_list(raw_traj.get("sources_ignored")),
        "key_decisions": _clean_string_list(raw_traj.get("key_decisions")),
        "uncertainties": _clean_string_list(raw_traj.get("uncertainties")),
    }
    note_title = "" if parsed.get("note_title") is None else str(parsed.get("note_title")).strip()
    return {"note_title": note_title, "items": items, "trajectory": trajectory}


def image_fingerprint(
    *,
    prompt_sha256: str,
    output_language: str,
    model: str | None,
    image_sha256: str,
    source: str,
    captured_at: str,
    max_width: int = 1280,
) -> str:
    payload = {
        "cache_version": IMAGE_CACHE_VERSION,
        "pipeline_version": PIPELINE_VERSION,
        "prompt_sha256": prompt_sha256,
        "output_language": output_language,
        "model": model,
        "image_sha256": image_sha256,
        "source": source,
        "captured_at": captured_at,
        "max_width": max_width,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def analyze_image(
    record: dict[str, Any],
    item_dir: Path,
    base_instructions: str,
    *,
    output_language: str = "en",
    model: str | None = None,
    attach: str | None = None,
    max_width: int = 1280,
    max_retries: int = 2,
    force_rechunk: bool = False,
    reporter: Reporter | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run pass-1 extraction for one image into normalized `image_note` items with cache."""
    reporter = reporter or Reporter()
    language = output_language if output_language in SUPPORTED_LANGUAGES else "en"
    source = str(record["source"])
    captured_at = str(record.get("captured_at") or "")
    image_path = Path(str(record["path"]))
    item_dir = Path(item_dir)
    item_dir.mkdir(parents=True, exist_ok=True)

    check_cancelled(cancel_event, f"before image {source}")
    prompt_sha = hashlib.sha256(base_instructions.encode("utf-8")).hexdigest()
    fingerprint = image_fingerprint(
        prompt_sha256=prompt_sha,
        output_language=language,
        model=model,
        image_sha256=str(record.get("file_sha256") or ""),
        source=source,
        captured_at=captured_at,
        max_width=max_width,
    )
    result_file = item_dir / "result.json"
    meta_file = item_dir / "meta.json"
    working_copy = item_dir / "image.jpg"

    if not force_rechunk and result_file.exists() and meta_file.exists():
        cache_hit = False
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            cache_hit = meta.get("fingerprint") == fingerprint
        except (OSError, json.JSONDecodeError):
            cache_hit = False
        if cache_hit:
            try:
                cached = json.loads(result_file.read_text(encoding="utf-8"))
                cached_items = [normalize_item(raw) for raw in cached.get("items", [])]
                note_title = str(cached.get("note_title") or "")
                trajectory = cached.get("trajectory") if isinstance(cached.get("trajectory"), dict) else {}
                reporter.log(
                    f"[image] Reused cached extraction for {source} ({len(cached_items)} items).",
                    event="image_reused",
                    source=source,
                    items=len(cached_items),
                )
                return {
                    "note_title": note_title,
                    "items": cached_items,
                    "trajectory": trajectory,
                    "cache_hit": True,
                    "source": source,
                    "captured_at": captured_at,
                    "image_path": str(working_copy),
                    "item_dir": str(item_dir),
                }
            except Exception as exc:
                reporter.log(
                    f"[image] Cached extraction for {source} invalid ({exc}); regenerating.",
                    event="image_cache_invalid",
                    source=source,
                    error=str(exc),
                )
        else:
            reporter.log(
                f"[image] Cache stale for {source} (prompt/language/model/image changed); regenerating.",
                event="image_cache_stale",
                source=source,
            )
    elif force_rechunk and result_file.exists():
        reporter.log(
            f"[image] --force-rechunk: ignoring cached extraction for {source}.",
            event="image_force_rechunk",
            source=source,
        )

    reporter.event("image_prepare_started", source=source, image_file=str(image_path))
    check_cancelled(cancel_event, f"before preparing {source}")
    prep = prepare_image_copy(image_path, working_copy, max_width=max_width)
    reporter.event(
        "image_prepare_completed",
        source=source,
        work_image=str(working_copy),
        width=prep["width"],
        height=prep["height"],
    )

    last_err: str | None = None
    for attempt in range(max_retries + 1):
        check_cancelled(cancel_event, f"before {source} attempt {attempt + 1}")
        prompt = build_image_agent_prompt(
            base_instructions,
            image_path=working_copy,
            source_name=source,
            captured_at=captured_at,
            output_language=language,
            repair_error=last_err,
        )
        reporter.log(
            f"[image] Extracting {source} (attempt {attempt + 1}/{max_retries + 1})...",
            event="image_extraction_attempt",
            source=source,
            attempt=attempt + 1,
            max_attempts=max_retries + 1,
        )
        try:
            raw = invoke_opencode(
                prompt, run_dir=item_dir, workdir=Path.cwd(), model=model, attach=attach,
                cancel_event=cancel_event,
            )
            (item_dir / f"raw_attempt_{attempt}.txt").write_text(raw, encoding="utf-8")
            parsed = extract_json_object(raw)
            try:
                validated = validate_image_response(
                    parsed,
                    source=source,
                    captured_at=captured_at,
                    output_language=language,
                )
            except ValueError as exc:
                raise ValidationRepairError(str(exc)) from exc
            result_file.write_text(json.dumps(validated, ensure_ascii=False, indent=2), encoding="utf-8")
            cache_meta = {
                "cache_version": IMAGE_CACHE_VERSION,
                "pipeline_version": PIPELINE_VERSION,
                "fingerprint": fingerprint,
                "prompt_sha256": prompt_sha,
                "output_language": language,
                "model": model,
                "image_sha256": str(record.get("file_sha256") or ""),
                "max_width": max_width,
                "source": source,
                "captured_at": captured_at,
                "created_at": datetime.now().isoformat(timespec="seconds"),
            }
            meta_file.write_text(json.dumps(cache_meta, ensure_ascii=False, indent=2), encoding="utf-8")
            reporter.log(
                f"[image] Extracted {source}: {len(validated['items'])} item(s).",
                event="image_extraction_completed",
                source=source,
                items=len(validated["items"]),
                cache_hit=False,
            )
            return {
                **validated,
                "cache_hit": False,
                "source": source,
                "captured_at": captured_at,
                "image_path": str(working_copy),
                "item_dir": str(item_dir),
            }
        except (FileNotFoundError, PipelineCancelled, FatalError):
            raise
        except Exception as exc:
            if not is_retryable(exc):
                raise
            last_err = str(exc)
            reporter.log(
                f"[image] Extraction failed for {source} on attempt {attempt + 1}: {last_err}",
                event="image_extraction_failed",
                source=source,
                attempt=attempt + 1,
                error=last_err,
            )
    raise RuntimeError(f"Failed to analyze image {source}: {last_err}")


def process_image_file(
    record: dict[str, Any],
    *,
    work_root: Path,
    output_root: Path,
    base_instructions: str,
    output_language: str = "en",
    model: str | None = None,
    attach: str | None = None,
    max_width: int = 1280,
    max_retries: int = 2,
    force_rechunk: bool = False,
    filename_mode: str = "content",
    slug_max_length: int = DEFAULT_SLUG_MAX_LENGTH,
    analysis_result: dict[str, Any] | None = None,
    reporter: Reporter | None = None,
    emit: EventCallback | None = None,
    events_jsonl: bool = False,
    cancel_event: threading.Event | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    """Process one standalone image into a Markdown note + work artifacts."""
    reporter = reporter or Reporter(emit=emit, jsonl=events_jsonl, quiet=quiet)
    started_at = datetime.now()
    source = str(record["source"])
    stem = output_stem_for_source(source)
    language = output_language if output_language in SUPPORTED_LANGUAGES else "en"
    work_root = Path(work_root)
    output_root = Path(output_root)
    container_dir = image_work_dir(work_root, stem)
    item_dir = container_dir / "items" / image_slug(record)
    output_root.mkdir(parents=True, exist_ok=True)
    container_dir.mkdir(parents=True, exist_ok=True)

    reporter.event(
        "run_started",
        kind="image_note",
        source=source,
        stem=stem,
        output_language=language,
        force_rechunk=force_rechunk,
    )
    try:
        check_cancelled(cancel_event, "before image job")
        if analysis_result is not None:
            result = analysis_result
        else:
            result = analyze_image(
                record,
                item_dir,
                base_instructions,
                output_language=language,
                model=model,
                attach=attach,
                max_width=max_width,
                max_retries=max_retries,
                force_rechunk=force_rechunk,
                reporter=reporter,
                cancel_event=cancel_event,
            )
        items = result["items"]
        note_title = str(result.get("note_title") or "").strip()
        markdown = render_image_markdown(
            note_title,
            source=source,
            captured_at=str(record.get("captured_at") or ""),
            items=items,
        )
        with output_lock():
            namer = OutputNamer(work_root, output_root, mode=filename_mode, max_length=slug_max_length)
            content_sha = str(record.get("file_sha256") or "")
            if not content_sha:
                try:
                    content_sha = file_sha256(Path(str(record["path"])))
                except OSError:
                    content_sha = hashlib.sha256(source.encode("utf-8")).hexdigest()
            source_key = f"image:{content_sha}"
            output_filename = namer.allocate(source_key=source_key, title=note_title, fallback_stem=stem)
            output_path = output_root / output_filename
            output_path.write_text(markdown, encoding="utf-8")
            cleanup = namer.commit(
                source_key=source_key,
                filename=output_filename,
                title=note_title or stem,
                kind="image_note",
                markdown=markdown,
            )
        trajectory: dict[str, Any] = dict(result.get("trajectory") or {})
        trajectory.update({
            "kind": "image_note",
            "source": source,
            "captured_at": str(record.get("captured_at") or ""),
            "image_file": str(record["path"]),
            "work_image": result.get("image_path"),
            "pipeline_version": PIPELINE_VERSION,
            "output_language": language,
            "filename_mode": namer.mode,
            "output_file": output_filename,
            "output_slug": output_path.stem,
            "prompt_sha256": hashlib.sha256(base_instructions.encode("utf-8")).hexdigest(),
            "model": model,
            "item_rationales": [
                {
                    "title": item["title"],
                    "category": item["category"],
                    "rationale": item.get("selection_rationale", ""),
                    "tags": item.get("tags", []),
                }
                for item in items
            ],
        })
        if cleanup["previous_filename"] and cleanup["previous_filename"].lower() != output_filename.lower():
            reporter.event(
                "output_renamed",
                kind="image_note",
                source=source,
                previous_output=cleanup["previous_filename"],
                output=output_filename,
                removed_previous=cleanup["removed_previous"],
                kept_modified_previous=cleanup["kept_modified_previous"],
            )

        items_path = container_dir / "items.json"
        trajectory_path = container_dir / "trajectory.json"
        trajectory_md_path = container_dir / "trajectory.md"
        items_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        trajectory_path.write_text(json.dumps(trajectory, ensure_ascii=False, indent=2), encoding="utf-8")
        trajectory_md_path.write_text(
            render_note_trajectory_md(note_title or stem, trajectory),
            encoding="utf-8",
        )

        result_payload = {
            "kind": "image_note",
            "source": source,
            "stem": stem,
            "md_path": str(output_path),
            "output_name": output_filename,
            "title_slug": output_path.stem,
            "title": note_title or stem,
            "work_dir": str(container_dir),
            "items": len(items),
            "note_title": note_title or stem,
            "output_language": language,
            "captured_at": str(record.get("captured_at") or ""),
            "cache_hit": bool(result.get("cache_hit")),
        }
        elapsed = round((datetime.now() - started_at).total_seconds(), 2)
        reporter.event(
            "artifacts_written",
            kind="image_note",
            source=source,
            md_path=str(output_path),
            items_path=str(items_path),
            trajectory_path=str(trajectory_path),
            trajectory_md_path=str(trajectory_md_path),
            items=len(items),
        )
        reporter.log(
            f"[image] Done -> {output_path} ({len(items)} items) [{language}]",
            event="run_completed",
            kind="image_note",
            source=source,
            stem=stem,
            md_path=str(output_path),
            items=len(items),
            output_language=language,
            elapsed_sec=elapsed,
        )
        return result_payload
    except PipelineCancelled as exc:
        reporter.event("run_cancelled", kind="image_note", source=source, reason=str(exc))
        raise
    except Exception as exc:
        reporter.event("run_failed", kind="image_note", source=source, error=str(exc))
        raise


def run_image_inputs(
    image_paths: list[Path],
    *,
    source_root: Path,
    work_root: Path,
    output_root: Path,
    base_instructions: str,
    output_language: str = "en",
    model: str | None = None,
    attach: str | None = None,
    max_width: int = 1280,
    hash_threshold: int = 5,
    max_retries: int = 2,
    force_rechunk: bool = False,
    filename_mode: str = "content",
    slug_max_length: int = DEFAULT_SLUG_MAX_LENGTH,
    max_workers: int = DEFAULT_MAX_WORKERS,
    emit: EventCallback | None = None,
    events_jsonl: bool = False,
    cancel_event: threading.Event | None = None,
    quiet: bool = False,
) -> list[dict[str, Any]]:
    """Process a set of loose images individually, deduping accidental pHash duplicates first."""
    reporter = Reporter(emit=emit, jsonl=events_jsonl, quiet=quiet)
    records = [make_image_record(path, source_root) for path in image_paths]
    check_cancelled(cancel_event, "before image discovery")
    kept, duplicates = dedupe_image_records(records, hash_threshold)
    if duplicates:
        logs_dir = Path(work_root) / "_logs" / "images"
        logs_dir.mkdir(parents=True, exist_ok=True)
        dedupe_path = logs_dir / "image_dedupe.json"
        dedupe_path.write_text(
            json.dumps({"kept": [r["source"] for r in kept], "duplicates": duplicates}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        for duplicate in duplicates:
            reporter.log(
                f"[image] Skipping duplicate {duplicate['source']} (matches {duplicate['duplicate_of']}).",
                event="image_duplicate_skipped",
                source=duplicate["source"],
                duplicate_of=duplicate["duplicate_of"],
                phash_distance=duplicate["phash_distance"],
            )
    def _analyze(record: dict[str, Any]) -> dict[str, Any]:
        check_cancelled(cancel_event, "before next image")
        source = str(record["source"])
        stem = output_stem_for_source(source)
        item_dir = image_work_dir(work_root, stem) / "items" / image_slug(record)
        try:
            return analyze_image(
                record,
                item_dir,
                base_instructions,
                output_language=output_language,
                model=model,
                attach=attach,
                max_width=max_width,
                max_retries=max_retries,
                force_rechunk=force_rechunk,
                reporter=reporter,
                cancel_event=cancel_event,
            )
        except PipelineCancelled as exc:
            reporter.event("run_cancelled", kind="image_note", source=source, reason=str(exc))
            raise
        except Exception as exc:
            reporter.event("run_failed", kind="image_note", source=source, error=str(exc))
            raise

    # Extraction (the expensive LLM calls) runs in the bounded pool; finalization
    # runs sequentially in input order so filename allocation stays deterministic.
    analyzed = run_ordered(kept, _analyze, max_workers=max_workers, cancel_event=cancel_event)
    results: list[dict[str, Any]] = []
    for record, analysis in zip(kept, analyzed):
        check_cancelled(cancel_event, "before next image")
        results.append(
            process_image_file(
                record,
                work_root=work_root,
                output_root=output_root,
                base_instructions=base_instructions,
                output_language=output_language,
                model=model,
                attach=attach,
                max_width=max_width,
                max_retries=max_retries,
                force_rechunk=force_rechunk,
                filename_mode=filename_mode,
                slug_max_length=slug_max_length,
                analysis_result=analysis,
                emit=emit,
                events_jsonl=events_jsonl,
                cancel_event=cancel_event,
                quiet=quiet,
            )
        )
    return results


__all__ = [
    "IMAGE_CACHE_VERSION",
    "IMAGE_EXTS",
    "analyze_image",
    "captured_at_for_image",
    "dedupe_image_records",
    "file_sha256",
    "image_fingerprint",
    "image_slug",
    "is_image_file",
    "list_images",
    "make_image_record",
    "output_stem_for_source",
    "prepare_image_copy",
    "process_image_file",
    "run_image_inputs",
    "validate_image_response",
]
