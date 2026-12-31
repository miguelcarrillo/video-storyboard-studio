"""Image-folder bundle synthesis (M2): two-pass extraction + coherence merge."""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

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
from pipeline.images import (
    analyze_image,
    dedupe_image_records,
    file_sha256,
    image_slug,
    list_images,
    make_image_record,
)
from pipeline.naming import DEFAULT_SLUG_MAX_LENGTH, OutputNamer, output_lock
from pipeline.opencode import extract_json_object, invoke_opencode
from pipeline.parallel import run_ordered
from pipeline.prompts import build_bundle_agent_prompt
from pipeline.workspace import bundle_work_dir
from pipeline.render_md import render_bundle_markdown, render_note_trajectory_md
from pipeline.schema import SUPPORTED_LANGUAGES, normalize_category

BUNDLE_CACHE_VERSION = 1
MAX_BUNDLE_ITEMS = 300


def _clean_list(value: object) -> list[str]:
    if value is None:
        return []
    entries = value if isinstance(value, list) else [value]
    out: list[str] = []
    for entry in entries:
        text = "" if entry is None else str(entry).strip()
        if text:
            out.append(text)
    return out


def _clean_text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _source_maps(valid_sources: list[str]) -> tuple[set[str], dict[str, list[str]]]:
    valid: set[str] = set()
    by_basename: dict[str, list[str]] = {}
    for raw in valid_sources:
        canonical = str(raw).strip().replace("\\", "/")
        while canonical.startswith("./"):
            canonical = canonical[2:]
        if not canonical:
            continue
        valid.add(canonical)
        by_basename.setdefault(Path(canonical).name, []).append(canonical)
    return valid, by_basename


def _resolve_source_ref(ref: str, valid: set[str], by_basename: dict[str, list[str]]) -> str | None:
    text = str(ref).strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    if text in valid:
        return text
    matches = by_basename.get(Path(text).name, [])
    if len(matches) == 1:
        return matches[0]
    return None


def validate_bundle_response(
    parsed: dict[str, Any],
    *,
    valid_sources: list[str],
    output_language: str = "en",
) -> dict[str, Any]:
    """Validate pass-2 merged bundle JSON, enforcing real source references and schema fields."""
    if not isinstance(parsed, dict):
        raise ValueError("Bundle response must be a JSON object.")

    title = _clean_text(parsed.get("title"))
    if not title:
        raise ValueError("Missing non-empty 'title' in bundle JSON output.")

    raw_items = parsed.get("items")
    if not isinstance(raw_items, list):
        raise ValueError("Missing top-level 'items' list in bundle JSON output.")

    valid, by_basename = _source_maps(valid_sources)
    items: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_items, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"Item #{index}: bundle item must be an object.")
        item_title = _clean_text(raw.get("title"))
        if not item_title:
            raise ValueError(f"Item #{index}: missing non-empty 'title'.")
        raw_refs = raw.get("source_refs")
        if isinstance(raw_refs, str):
            raw_refs = [raw_refs]
        if not isinstance(raw_refs, list) or not raw_refs:
            raise ValueError(f"Item #{index}: missing non-empty 'source_refs'.")
        resolved_refs: list[str] = []
        unknown_refs: list[str] = []
        for ref in raw_refs:
            if not isinstance(ref, str):
                unknown_refs.append(str(ref))
                continue
            resolved = _resolve_source_ref(ref, valid, by_basename)
            if resolved is None:
                unknown_refs.append(ref)
            elif resolved not in resolved_refs:
                resolved_refs.append(resolved)
        if unknown_refs:
            raise ValueError(
                f"Item #{index}: unknown source_ref(s): {', '.join(unknown_refs)}. "
                f"Valid sources: {', '.join(sorted(valid))}"
            )
        items.append({
            "category": normalize_category(raw.get("category")),
            "title": item_title,
            "summary": _clean_text(raw.get("summary", raw.get("speech_summary", ""))),
            "sub_points": _clean_list(raw.get("sub_points", raw.get("key_points", []))),
            "tags": _clean_list(raw.get("tags", [])),
            "source_refs": resolved_refs,
            "selection_rationale": _clean_text(raw.get("selection_rationale", raw.get("rationale", ""))),
        })

    raw_traj = parsed.get("trajectory") if isinstance(parsed.get("trajectory"), dict) else {}
    trajectory = {
        "sources_used": _clean_list(raw_traj.get("sources_used")) or ["image items"],
        "sources_ignored": _clean_list(raw_traj.get("sources_ignored")),
        "key_decisions": _clean_list(raw_traj.get("key_decisions")),
        "uncertainties": _clean_list(raw_traj.get("uncertainties")),
    }
    return {
        "title": title,
        "overall_summary": _clean_text(parsed.get("overall_summary")),
        "tags": _clean_list(parsed.get("tags", [])),
        "items": items,
        "trajectory": trajectory,
    }


def bundle_fingerprint(
    *,
    prompt_sha256: str,
    output_language: str,
    model: str | None,
    bundle_name: str,
    items: list[dict[str, Any]],
    sources: list[str],
) -> str:
    payload = {
        "cache_version": BUNDLE_CACHE_VERSION,
        "pipeline_version": PIPELINE_VERSION,
        "prompt_sha256": prompt_sha256,
        "output_language": output_language,
        "model": model,
        "bundle_name": bundle_name,
        "items": items,
        "sources": sources,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def run_bundle_job(
    bundle_dir: Path,
    *,
    bundle_name: str | None = None,
    work_root: Path,
    output_root: Path,
    image_instructions: str,
    bundle_instructions: str,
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
    reporter: Reporter | None = None,
    emit: EventCallback | None = None,
    events_jsonl: bool = False,
    cancel_event: threading.Event | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    """Process one image folder as a topic bundle: pass 1 per image, pass 2 merge."""
    bundle_dir = Path(bundle_dir)
    name = bundle_name or bundle_dir.name
    reporter = reporter or Reporter(emit=emit, jsonl=events_jsonl, quiet=quiet)
    started_at = datetime.now()
    language = output_language if output_language in SUPPORTED_LANGUAGES else "en"
    work_root = Path(work_root)
    output_root = Path(output_root)
    container_dir = bundle_work_dir(work_root, name)
    container_dir.mkdir(parents=True, exist_ok=True)
    output_root.mkdir(parents=True, exist_ok=True)

    image_paths = list_images(bundle_dir, recursive=True)
    if not image_paths:
        raise ValueError(f"No images found in bundle folder: {bundle_dir}")

    reporter.event(
        "run_started",
        kind="image_bundle",
        bundle=name,
        bundle_dir=str(bundle_dir),
        images=len(image_paths),
        output_language=language,
        force_rechunk=force_rechunk,
    )
    try:
        check_cancelled(cancel_event, f"before bundle {name}")
        records = [make_image_record(path, source_root=bundle_dir) for path in image_paths]
        kept, duplicates = dedupe_image_records(records, hash_threshold)
        reporter.log(
            f"[bundle] {name}: {len(image_paths)} image(s), {len(kept)} kept after pHash dedupe"
            + (f", {len(duplicates)} duplicate(s) skipped." if duplicates else "."),
            event="bundle_plan",
            kind="image_bundle",
            bundle=name,
            images=len(image_paths),
            kept=len(kept),
            duplicates=len(duplicates),
        )
        for duplicate in duplicates:
            reporter.log(
                f"[bundle] {name}: skipping duplicate {duplicate['source']} (matches {duplicate['duplicate_of']}).",
                event="image_duplicate_skipped",
                kind="image_bundle",
                bundle=name,
                source=duplicate["source"],
                duplicate_of=duplicate["duplicate_of"],
                phash_distance=duplicate["phash_distance"],
            )

        pass1_items: list[dict[str, Any]] = []
        item_rationales: list[dict[str, Any]] = []
        key_decisions: list[str] = []
        uncertainties: list[str] = []
        kept_sources = [str(record["source"]) for record in kept]

        def _analyze_record(record: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
            check_cancelled(cancel_event, f"before {record['source']}")
            item_dir = container_dir / "items" / image_slug(record)
            result = analyze_image(
                record,
                item_dir,
                image_instructions,
                output_language=language,
                model=model,
                attach=attach,
                max_width=max_width,
                max_retries=max_retries,
                force_rechunk=force_rechunk,
                reporter=reporter,
                cancel_event=cancel_event,
            )
            return record, result

        pass1_results = run_ordered(kept, _analyze_record, max_workers=max_workers, cancel_event=cancel_event)
        for record, result in pass1_results:
            items = result["items"]
            pass1_items.extend(items)
            for item in items:
                item_rationales.append({
                    "source": record["source"],
                    "title": item["title"],
                    "category": item["category"],
                    "rationale": item.get("selection_rationale", ""),
                })
            item_traj = result.get("trajectory") or {}
            for decision in item_traj.get("key_decisions", []):
                key_decisions.append(f"[{record['source']}] {decision}")
            for uncertainty in item_traj.get("uncertainties", []):
                uncertainties.append(f"[{record['source']}] {uncertainty}")
            reporter.event(
                "bundle_pass1_item_done",
                kind="image_bundle",
                bundle=name,
                source=record["source"],
                items=len(items),
                cache_hit=bool(result.get("cache_hit")),
            )

        (container_dir / "items_pass1.json").write_text(
            json.dumps(pass1_items, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        reporter.event(
            "bundle_pass1_completed",
            kind="image_bundle",
            bundle=name,
            sources=len(kept),
            items=len(pass1_items),
        )

        duplicate_records = [
            {
                "source": duplicate["source"],
                "duplicate_of": duplicate["duplicate_of"],
                "phash_distance": duplicate["phash_distance"],
            }
            for duplicate in duplicates
        ]
        if duplicate_records:
            key_decisions.append(
                "Skipped duplicate image(s) via pHash: "
                + ", ".join(f"{d['source']} -> {d['duplicate_of']}" for d in duplicate_records)
            )

        bundle_prompt_sha = hashlib.sha256(bundle_instructions.encode("utf-8")).hexdigest()
        bundle_result: dict[str, Any] | None = None
        pass2_cache_hit = False

        if not pass1_items:
            reporter.event("bundle_no_items", kind="image_bundle", bundle=name)
            key_decisions.append("No substantive items extracted in pass 1; skipped pass-2 merge.")
            bundle_result = {
                "title": name,
                "overall_summary": "",
                "tags": [],
                "items": [],
                "trajectory": {"sources_used": [], "sources_ignored": [], "key_decisions": [], "uncertainties": []},
            }
        else:
            if len(pass1_items) > MAX_BUNDLE_ITEMS:
                raise RuntimeError(
                    f"Bundle '{name}' produced {len(pass1_items)} pass-1 items, exceeding limit "
                    f"{MAX_BUNDLE_ITEMS}; split the folder into smaller bundles."
                )
            fingerprint = bundle_fingerprint(
                prompt_sha256=bundle_prompt_sha,
                output_language=language,
                model=model,
                bundle_name=name,
                items=pass1_items,
                sources=kept_sources,
            )
            result_file = container_dir / "bundle_result.json"
            meta_file = container_dir / "bundle_meta.json"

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
                        bundle_result = validate_bundle_response(
                            cached,
                            valid_sources=kept_sources,
                            output_language=language,
                        )
                        pass2_cache_hit = True
                        reporter.log(
                            f"[bundle] Reused cached merge for {name} ({len(bundle_result['items'])} items).",
                            event="bundle_reused",
                            kind="image_bundle",
                            bundle=name,
                            items=len(bundle_result["items"]),
                        )
                    except Exception as exc:
                        reporter.log(
                            f"[bundle] Cached merge for {name} invalid ({exc}); regenerating.",
                            event="bundle_cache_invalid",
                            kind="image_bundle",
                            bundle=name,
                            error=str(exc),
                        )
                else:
                    reporter.log(
                        f"[bundle] Cache stale for {name} (bundle prompt/language/model/items changed); regenerating.",
                        event="bundle_cache_stale",
                        kind="image_bundle",
                        bundle=name,
                    )
            elif force_rechunk and result_file.exists():
                reporter.log(
                    f"[bundle] --force-rechunk: ignoring cached merge for {name}.",
                    event="bundle_force_rechunk",
                    kind="image_bundle",
                    bundle=name,
                )

            if bundle_result is None:
                last_err: str | None = None
                for attempt in range(max_retries + 1):
                    check_cancelled(cancel_event, f"before {name} pass 2 attempt {attempt + 1}")
                    prompt = build_bundle_agent_prompt(
                        bundle_instructions,
                        bundle_name=name,
                        items=pass1_items,
                        sources=kept_sources,
                        output_language=language,
                        repair_error=last_err,
                    )
                    reporter.log(
                        f"[bundle] {name}: merging pass 2 (attempt {attempt + 1}/{max_retries + 1})...",
                        event="bundle_pass2_attempt",
                        kind="image_bundle",
                        bundle=name,
                        attempt=attempt + 1,
                        max_attempts=max_retries + 1,
                        items=len(pass1_items),
                    )
                    try:
                        raw = invoke_opencode(
                            prompt,
                            run_dir=container_dir,
                            workdir=Path.cwd(),
                            model=model,
                            attach=attach,
                            cancel_event=cancel_event,
                        )
                        (container_dir / f"bundle_raw_attempt_{attempt}.txt").write_text(raw, encoding="utf-8")
                        parsed = extract_json_object(raw)
                        try:
                            bundle_result = validate_bundle_response(
                                parsed,
                                valid_sources=kept_sources,
                                output_language=language,
                            )
                        except ValueError as exc:
                            raise ValidationRepairError(str(exc)) from exc
                        result_file.write_text(json.dumps(bundle_result, ensure_ascii=False, indent=2), encoding="utf-8")
                        cache_meta = {
                            "cache_version": BUNDLE_CACHE_VERSION,
                            "pipeline_version": PIPELINE_VERSION,
                            "fingerprint": fingerprint,
                            "prompt_sha256": bundle_prompt_sha,
                            "output_language": language,
                            "model": model,
                            "bundle_name": name,
                            "sources": kept_sources,
                            "item_count": len(pass1_items),
                            "created_at": datetime.now().isoformat(timespec="seconds"),
                        }
                        meta_file.write_text(json.dumps(cache_meta, ensure_ascii=False, indent=2), encoding="utf-8")
                        reporter.log(
                            f"[bundle] {name}: merged {len(pass1_items)} item(s) into {len(bundle_result['items'])} item(s).",
                            event="bundle_pass2_completed",
                            kind="image_bundle",
                            bundle=name,
                            items=len(bundle_result["items"]),
                            cache_hit=False,
                        )
                        break
                    except (FileNotFoundError, PipelineCancelled, FatalError):
                        raise
                    except Exception as exc:
                        if not is_retryable(exc):
                            raise
                        last_err = str(exc)
                        reporter.log(
                            f"[bundle] {name}: merge attempt {attempt + 1} failed: {last_err}",
                            event="bundle_pass2_failed",
                            kind="image_bundle",
                            bundle=name,
                            attempt=attempt + 1,
                            error=last_err,
                        )
                if bundle_result is None:
                    raise RuntimeError(f"Failed to synthesize bundle {name}: {last_err}")

        assert bundle_result is not None
        merged_traj = bundle_result.get("trajectory") if isinstance(bundle_result.get("trajectory"), dict) else {}
        final_decisions = list(key_decisions)
        final_decisions.extend(f"[bundle] {d}" for d in merged_traj.get("key_decisions", []))
        final_uncertainties = list(uncertainties)
        final_uncertainties.extend(f"[bundle] {u}" for u in merged_traj.get("uncertainties", []))
        trajectory: dict[str, Any] = {
            "kind": "image_bundle",
            "bundle_name": name,
            "bundle_dir": str(bundle_dir),
            "sources_used": [f"image ({source})" for source in kept_sources],
            "sources_ignored": [
                f"duplicate image: {d['source']} (matches {d['duplicate_of']})" for d in duplicates
            ],
            "key_decisions": final_decisions,
            "uncertainties": final_uncertainties,
            "item_rationales": item_rationales,
            "merged_item_rationales": [
                {
                    "title": item["title"],
                    "category": item["category"],
                    "source_refs": item["source_refs"],
                    "rationale": item.get("selection_rationale", ""),
                }
                for item in bundle_result["items"]
            ],
            "pipeline_version": PIPELINE_VERSION,
            "output_language": language,
            "prompt_sha256": hashlib.sha256(image_instructions.encode("utf-8")).hexdigest(),
            "bundle_prompt_sha256": bundle_prompt_sha,
            "model": model,
            "image_count": len(image_paths),
            "kept_image_count": len(kept),
            "pass1_item_count": len(pass1_items),
            "merged_item_count": len(bundle_result["items"]),
            "duplicates": duplicate_records,
            "pass2_cache_hit": pass2_cache_hit,
        }

        final_bundle = {
            "title": bundle_result["title"],
            "overall_summary": bundle_result["overall_summary"],
            "tags": bundle_result["tags"],
            "items": bundle_result["items"],
            "sources": kept_sources,
            "bundle_name": name,
        }
        markdown = render_bundle_markdown(final_bundle, sources=kept_sources, language=language)
        digest = hashlib.sha256()
        for image_path in image_paths:
            rel = image_path.relative_to(bundle_dir).as_posix()
            digest.update(rel.encode("utf-8"))
            digest.update(b"\0")
            digest.update(file_sha256(image_path).encode("ascii"))
            digest.update(b"\n")
        content_key = digest.hexdigest()
        with output_lock():
            namer = OutputNamer(work_root, output_root, mode=filename_mode, max_length=slug_max_length)
            source_key = f"bundle:{content_key}"
            output_filename = namer.allocate(
                source_key=source_key,
                title=final_bundle["title"],
                fallback_stem=name,
            )
            output_path = output_root / output_filename
            output_path.write_text(markdown, encoding="utf-8")
            cleanup = namer.commit(
                source_key=source_key,
                filename=output_filename,
                title=final_bundle["title"],
                kind="image_bundle",
                markdown=markdown,
            )
        trajectory["filename_mode"] = namer.mode
        trajectory["output_file"] = output_filename
        trajectory["output_slug"] = output_path.stem

        bundle_json_path = container_dir / "bundle.json"
        trajectory_path = container_dir / "trajectory.json"
        trajectory_md_path = container_dir / "trajectory.md"
        bundle_json_path.write_text(json.dumps(final_bundle, ensure_ascii=False, indent=2), encoding="utf-8")
        trajectory_path.write_text(json.dumps(trajectory, ensure_ascii=False, indent=2), encoding="utf-8")
        trajectory_md_path.write_text(
            render_note_trajectory_md(final_bundle["title"], trajectory),
            encoding="utf-8",
        )

        if cleanup["previous_filename"] and cleanup["previous_filename"].lower() != output_filename.lower():
            reporter.event(
                "output_renamed",
                kind="image_bundle",
                bundle=name,
                previous_output=cleanup["previous_filename"],
                output=output_filename,
                removed_previous=cleanup["removed_previous"],
                kept_modified_previous=cleanup["kept_modified_previous"],
            )

        result_payload = {
            "kind": "image_bundle",
            "bundle_name": name,
            "bundle_dir": str(bundle_dir),
            "md_path": str(output_path),
            "output_name": output_filename,
            "title_slug": output_path.stem,
            "work_dir": str(container_dir),
            "bundle_json_path": str(bundle_json_path),
            "trajectory_path": str(trajectory_path),
            "images": len(image_paths),
            "sources": len(kept),
            "items_pass1": len(pass1_items),
            "items": len(final_bundle["items"]),
            "title": final_bundle["title"],
            "output_language": language,
            "cache_hit": pass2_cache_hit,
        }
        elapsed = round((datetime.now() - started_at).total_seconds(), 2)
        reporter.event(
            "artifacts_written",
            kind="image_bundle",
            bundle=name,
            md_path=str(output_path),
            bundle_json_path=str(bundle_json_path),
            trajectory_path=str(trajectory_path),
            trajectory_md_path=str(trajectory_md_path),
            items=len(final_bundle["items"]),
        )
        reporter.log(
            f"[bundle] Done -> {output_path} ({len(final_bundle['items'])} items) [{language}]",
            event="run_completed",
            kind="image_bundle",
            bundle=name,
            md_path=str(output_path),
            items=len(final_bundle["items"]),
            output_language=language,
            elapsed_sec=elapsed,
        )
        return result_payload
    except PipelineCancelled as exc:
        reporter.event("run_cancelled", kind="image_bundle", bundle=name, reason=str(exc))
        raise
    except Exception as exc:
        reporter.event("run_failed", kind="image_bundle", bundle=name, error=str(exc))
        raise


__all__ = [
    "BUNDLE_CACHE_VERSION",
    "MAX_BUNDLE_ITEMS",
    "bundle_fingerprint",
    "run_bundle_job",
    "validate_bundle_response",
]
