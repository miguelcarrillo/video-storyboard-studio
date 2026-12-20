import argparse
import base64
import hashlib
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import imagehash
from faster_whisper import WhisperModel
from PIL import Image

from pipeline import PIPELINE_VERSION
from pipeline.bundle import run_bundle_job
from pipeline.errors import PipelineCancelled, check_cancelled
from pipeline.events import EventCallback, Reporter
from pipeline.images import list_images, run_image_inputs
from pipeline.naming import DEFAULT_SLUG_MAX_LENGTH, FILENAME_MODES
from pipeline.opencode import extract_json_object, invoke_opencode
from pipeline.prompts import LANGUAGE_RULES as LANGUAGE_PROMPTS
from pipeline.schema import ALLOWED_CATEGORIES, SUPPORTED_LANGUAGES, normalize_category

CHUNK_CACHE_VERSION = 2
MAX_OVERALL_SUMMARY_CHARS = 600

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".avi"}

UI_TEXT = {
    "en": {
        "print": "Print / Save PDF",
        "hide_images": "Hide images",
        "show_images": "Show images",
        "no_frame": "No distinct frame selected",
        "categories": {category: category for category in ALLOWED_CATEGORIES},
    },
    "es": {
        "print": "Imprimir / Guardar PDF",
        "hide_images": "Ocultar imágenes",
        "show_images": "Mostrar imágenes",
        "no_frame": "No se seleccionó una imagen distinta",
        "categories": {
            "Concept": "Concepto",
            "Definition": "Definición",
            "Process/Workflow": "Proceso/Flujo de trabajo",
            "Instructions": "Instrucciones",
            "Pitfall": "Error común",
            "Comparison": "Comparación",
            "Reference/Bibliography": "Referencia/Bibliografía",
            "Diagram": "Diagrama",
        },
    },
}

BRAND_FONT_PATH = Path(__file__).resolve().parent / "system-design" / "fonts" / "jetbrains-mono-100-800.woff2"


def run_cmd(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def format_mmss(sec: float) -> str:
    total = max(0, int(round(sec)))
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def parse_finite_float(value: object, default: float = 0.0) -> float:
    """Convert a JSON value to a finite float without passing unknown types to float()."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def extract_audio(video_path: Path, wav_path: Path) -> None:
    res = run_cmd([
        "ffmpeg", "-y", "-i", str(video_path),
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        str(wav_path),
    ])
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg audio failed:\n{res.stderr}")


def transcribe_audio(wav_path: Path, model_size: str, device: str) -> list[dict]:
    compute_type = "int8" if device == "cpu" else "float16"
    model = WhisperModel(model_size, device=device, compute_type=compute_type)
    segments, _ = model.transcribe(str(wav_path), vad_filter=True)
    out = []
    for seg in segments:
        txt = seg.text.strip()
        if txt:
            out.append({
                "start": round(seg.start, 2),
                "end": round(seg.end, 2),
                "timestamp": format_mmss(seg.start),
                "text": txt,
            })
    return out


def extract_candidate_frames(
    video_path: Path,
    frames_dir: Path,
    sample_fps: float,
    hash_threshold: int,
    max_width: int = 1280,
) -> list[dict]:
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.glob("*.jpg"):
        old.unlink(missing_ok=True)

    raw_pattern = str(frames_dir / "raw_%05d.jpg")
    res = run_cmd([
        "ffmpeg", "-y", "-i", str(video_path),
        "-vf", f"fps={sample_fps},scale={max_width}:-2",
        "-q:v", "3",
        raw_pattern,
    ])
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg frame extraction failed:\n{res.stderr}")

    kept: list[dict] = []
    prev_hash: imagehash.ImageHash | None = None

    for idx, raw_file in enumerate(sorted(frames_dir.glob("raw_*.jpg"))):
        sec = round(idx / sample_fps, 2)
        with Image.open(raw_file) as im:
            ph = imagehash.phash(im.convert("RGB"))
        diff = 64 if prev_hash is None else int(ph - prev_hash)
        if diff >= hash_threshold:
            name = f"frame_{len(kept):04d}_{int(sec):04d}s.jpg"
            shutil.move(str(raw_file), str(frames_dir / name))
            kept.append({
                "file": name,
                "seconds": sec,
                "timestamp": format_mmss(sec),
                "phash_diff_from_prev": diff,
            })
            prev_hash = ph
        else:
            raw_file.unlink(missing_ok=True)

    return kept


def estimate_duration(transcript: list[dict], frames: list[dict]) -> float:
    max_t = max((parse_finite_float(s.get("end", s.get("start", 0.0))) for s in transcript), default=0.0)
    max_f = max((parse_finite_float(f.get("seconds", 0.0)) for f in frames), default=0.0)
    return max(max_t, max_f)


def build_time_windows(duration_sec: float, chunk_sec: float, overlap_sec: float) -> list[tuple[float, float]]:
    if duration_sec <= 0:
        return [(0.0, float("inf"))]
    if chunk_sec <= overlap_sec:
        raise ValueError("--chunk-seconds must be greater than --chunk-overlap-seconds.")

    windows: list[tuple[float, float]] = []
    start = 0.0
    step = chunk_sec - overlap_sec
    while start < duration_sec:
        end = min(duration_sec, start + chunk_sec)
        windows.append((round(start, 2), round(end, 2)))
        if end >= duration_sec:
            break
        start += step
    return windows or [(0.0, round(duration_sec, 2))]


def slice_for_window(
    transcript: list[dict],
    frames: list[dict],
    win_start: float,
    win_end: float,
    frame_tail_pad: float = 4.0,
) -> tuple[list[dict], list[dict]]:
    win_transcript = [
        seg for seg in transcript
        if parse_finite_float(seg.get("end", seg.get("start", 0.0))) >= win_start
        and parse_finite_float(seg.get("start", 0.0)) <= win_end
    ]
    win_frames = [
        fr for fr in frames
        if win_start <= parse_finite_float(fr.get("seconds", 0.0)) <= (win_end + frame_tail_pad)
    ]
    return win_transcript, win_frames


def chunk_fingerprint(
    *,
    base_instructions: str,
    output_language: str,
    model: str | None,
    win_start: float,
    win_end: float,
    win_transcript: list[dict],
    win_frames: list[dict],
) -> str:
    """Stable fingerprint of everything that can change a chunk's synthesis result."""
    payload = {
        "cache_version": CHUNK_CACHE_VERSION,
        "pipeline_version": PIPELINE_VERSION,
        "prompt_sha256": hashlib.sha256(base_instructions.encode("utf-8")).hexdigest(),
        "output_language": output_language,
        "model": model,
        "window": {"start": win_start, "end": win_end},
        "transcript": win_transcript,
        "frames": win_frames,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_agent_prompt(
    base_instructions: str,
    video_name: str,
    frames_dir: Path,
    excluded_files: list[str],
    transcript: list[dict],
    frames: list[dict],
    window_info: dict | None = None,
    repair_error: str | None = None,
    output_language: str = "en",
) -> str:
    payload = {
        "video_file": video_name,
        "frames_directory": str(frames_dir.resolve()),
        "excluded_files_ignored": excluded_files,
        "allowed_categories": sorted(ALLOWED_CATEGORIES),
        "transcript_segments": transcript,
        "candidate_frames": frames,
    }
    if window_info:
        payload["time_window"] = window_info

    language = output_language if output_language in SUPPORTED_LANGUAGES else "en"
    language_rule = f"\n{LANGUAGE_PROMPTS[language]}\n"

    window_rule = ""
    if window_info:
        window_rule = (
            f"\nTIME-WINDOW MODE ({window_info['window_label']}): "
            f"Only extract moments whose primary spoken beat falls inside [{window_info['start_sec']}s, {window_info['end_sec']}s]. "
            "You may match a frame slightly after start_sec (up to +4s) for visual reveal lag.\n"
        )

    repair_block = ""
    if repair_error:
        repair_block = (
            f"\nPREVIOUS ATTEMPT ERROR: {repair_error}\n"
            "Return ONLY a single valid JSON object matching the required keys and valid frame_file names.\n"
        )
    return (
        f"{base_instructions}\n{language_rule}{window_rule}{repair_block}\n"
        "Respond with ONLY valid JSON (no markdown fences, no extra commentary).\n\n"
        f"INPUT DATA:\n{json.dumps(payload, ensure_ascii=False, indent=2)}"
    )


def validate_and_split(
    parsed: dict[str, Any],
    valid_frames: set[str],
    fallback_title: str,
    video_name: str,
    excluded_files: list[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(parsed, dict) or not isinstance(parsed.get("moments"), list):
        raise ValueError("Missing top-level 'moments' list in JSON output.")

    def clean_text(value: object, default: str = "") -> str:
        if value is None:
            return default
        text = str(value).strip()
        return text or default

    def clean_list(value: object) -> list[str]:
        if isinstance(value, str):
            text = value.strip()
            return [text] if text else []
        if isinstance(value, list):
            items: list[str] = []
            for entry in value:
                text = clean_text(entry)
                if text:
                    items.append(text)
            return items
        return []

    def clean_sub_points(value: object) -> list[str]:
        if value is None:
            return []
        entries: list[object] = value if isinstance(value, list) else [value]
        points: list[str] = []
        for entry in entries:
            if isinstance(entry, dict):
                title = clean_text(entry.get("title"))
                body = ""
                for key in ("speech_summary", "summary", "text", "description", "point", "content"):
                    body = clean_text(entry.get(key))
                    if body:
                        break
                if title and body:
                    text = body if title.lower() in body.lower() else f"{title}: {body}"
                else:
                    text = body or title
            else:
                text = clean_text(entry)
            if not text:
                continue
            # Accept plain strings, multi-line blocks, and strings containing inline bullets.
            for line in text.splitlines():
                line = re.sub(r"^\s*(?:[-*•]+|\d+[.)])\s*", "", line).strip()
                if line:
                    points.append(line)
        return points

    def normalize_timestamp(value: object) -> str:
        text = clean_text(value)
        if not text:
            return ""
        return re.sub(
            r"(\d{1,2}:\d{2}(?::\d{2})?)\s*(?:-|–|—|~|to)\s*(\d{1,2}:\d{2}(?::\d{2})?)",
            r"\1–\2",
            text,
            flags=re.IGNORECASE,
        )

    moments: list[dict[str, Any]] = []
    for item in parsed["moments"]:
        if not isinstance(item, dict):
            continue

        ff_raw = item.get("frame_file")
        ff: str | None = None
        if isinstance(ff_raw, str):
            candidate = ff_raw.strip().replace("\\", "/")
            if candidate in valid_frames:
                ff = candidate
            else:
                # Accept paths like "frames/frame_0001.jpg" while storing the bare filename.
                basename = candidate.rsplit("/", 1)[-1]
                if basename in valid_frames:
                    ff = basename

        sec = parse_finite_float(item.get("seconds"), 0.0)
        if sec < 0:
            sec = 0.0

        raw_ts = item.get("timestamp")
        if not clean_text(raw_ts):
            raw_ts = item.get("time_range") or item.get("timestamp_range")
        ts = normalize_timestamp(raw_ts) or format_mmss(sec)

        end_ts = normalize_timestamp(
            item.get("end_timestamp")
            or item.get("timestamp_end")
            or item.get("end_time")
            or item.get("end_ts")
        )
        if not end_ts and "end_seconds" in item:
            end_sec = parse_finite_float(item.get("end_seconds"), 0.0)
            if end_sec > sec:
                end_ts = format_mmss(end_sec)
        if end_ts and "–" not in ts and end_ts != ts:
            ts = f"{ts}–{end_ts}"

        raw_summary = item.get("speech_summary")
        if raw_summary is None:
            raw_summary = item.get("summary")
        summary_points: list[str] = []
        if isinstance(raw_summary, (list, dict)):
            summary_points = clean_sub_points(raw_summary)
            speech_summary = " ".join(summary_points)
        else:
            speech_summary = clean_text(raw_summary)

        sub_points = clean_sub_points(item.get("sub_points"))
        for point in clean_sub_points(item.get("sections")):
            if point not in sub_points:
                sub_points.append(point)
        if not sub_points:
            sub_points = summary_points

        moments.append({
            "timestamp": ts,
            "seconds": sec,
            "category": normalize_category(item.get("category")),
            "title": clean_text(item.get("title") or "Key Concept", "Key Concept"),
            "speech_summary": speech_summary,
            "sub_points": sub_points,
            "transcript_excerpt": clean_text(item.get("transcript_excerpt")),
            "frame_file": ff,
            "selection_rationale": clean_text(item.get("selection_rationale")),
        })

    storyboard: dict[str, Any] = {
        "video_title": clean_text(parsed.get("video_title") or fallback_title, fallback_title),
        "overall_summary": clean_text(parsed.get("overall_summary")),
        "moments": moments,
    }

    raw_trajectory = parsed.get("trajectory")
    raw_traj: dict[str, Any] = raw_trajectory if isinstance(raw_trajectory, dict) else {}
    trajectory: dict[str, Any] = {
        "video_file": video_name,
        "sources_used": clean_list(raw_traj.get("sources_used")) or [f"transcript ({video_name})", "candidate_frames"],
        "sources_ignored": clean_list(raw_traj.get("sources_ignored")) or list(excluded_files),
        "key_decisions": clean_list(raw_traj.get("key_decisions")),
        "uncertainties": clean_list(raw_traj.get("uncertainties")),
        "moment_rationales": [
            {
                "timestamp": m["timestamp"],
                "title": m["title"],
                "frame_file": m["frame_file"],
                "rationale": m["selection_rationale"],
            }
            for m in moments
        ],
    }
    return storyboard, trajectory


def _norm_title_tokens(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", title.lower())
    stop = {"the", "a", "an", "and", "or", "to", "of", "in", "for", "with", "on", "is", "are"}
    return {w for w in words if len(w) > 2 and w not in stop}


def _truncate_summary(text: str, limit: int = MAX_OVERALL_SUMMARY_CHARS) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: max(1, limit - 1)].rsplit(" ", 1)[0].rstrip(" ,;:.")
    return (cut or text[: max(1, limit - 1)].rstrip()) + "…"


def merge_chunk_results(
    chunk_pairs: list[tuple[str, dict[str, Any], dict[str, Any]]],
    fallback_title: str,
    video_name: str,
    excluded_files: list[str],
    dedup_window_sec: float = 8.0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    video_title = fallback_title
    chunk_summaries: list[dict[str, str]] = []
    all_moments: list[dict[str, Any]] = []

    key_decisions: list[str] = []
    uncertainties: list[str] = []
    moment_rationales: list[dict[str, Any]] = []

    for label, sb, tr in chunk_pairs:
        if sb.get("video_title") and video_title == fallback_title:
            video_title = sb["video_title"]
        summary_text = str(sb.get("overall_summary") or "").strip()
        if summary_text:
            chunk_summaries.append({"chunk": label, "summary": summary_text})

        for m in sb.get("moments", []):
            m_copy = dict(m)
            m_copy["_chunk"] = label
            all_moments.append(m_copy)

        for d in tr.get("key_decisions", []):
            entry = f"[{label}] {d}"
            if entry not in key_decisions:
                key_decisions.append(entry)
        for u in tr.get("uncertainties", []):
            entry = f"[{label}] {u}"
            if entry not in uncertainties:
                uncertainties.append(entry)

    all_moments.sort(key=lambda m: parse_finite_float(m.get("seconds", 0.0)))

    deduped: list[dict[str, Any]] = []
    removed_count = 0
    for m in all_moments:
        sec = parse_finite_float(m.get("seconds", 0.0))
        ff = m.get("frame_file")
        toks = _norm_title_tokens(str(m.get("title", "")))

        duplicate_of_prev = False
        for prev in reversed(deduped):
            prev_sec = parse_finite_float(prev.get("seconds", 0.0))
            if (sec - prev_sec) > dedup_window_sec:
                break
            same_frame = bool(ff) and (ff == prev.get("frame_file"))
            prev_toks = _norm_title_tokens(str(prev.get("title", "")))
            overlap = (
                len(toks & prev_toks) / max(1, min(len(toks), len(prev_toks)))
                if (toks and prev_toks) else 0.0
            )
            if same_frame or (overlap >= 0.6 and (sec - prev_sec) <= dedup_window_sec):
                duplicate_of_prev = True
                if not prev.get("frame_file") and ff:
                    prev["frame_file"] = ff
                break

        if duplicate_of_prev:
            removed_count += 1
        else:
            m.pop("_chunk", None)
            deduped.append(m)
            moment_rationales.append({
                "timestamp": m["timestamp"],
                "title": m["title"],
                "frame_file": m["frame_file"],
                "rationale": m["selection_rationale"],
            })

    if removed_count > 0:
        key_decisions.append(f"Deduplicated {removed_count} overlapping boundary moment(s) across time windows.")

    if len(chunk_summaries) == 1:
        overall_summary = chunk_summaries[0]["summary"]
    elif chunk_summaries:
        combined = " ".join(item["summary"] for item in chunk_summaries)
        overall_summary = _truncate_summary(combined, MAX_OVERALL_SUMMARY_CHARS)
        if len(combined) > MAX_OVERALL_SUMMARY_CHARS:
            key_decisions.append(
                f"Chunk summaries preserved per window; overall_summary capped at {MAX_OVERALL_SUMMARY_CHARS} characters."
            )
    else:
        overall_summary = ""

    merged_storyboard = {
        "video_title": video_title,
        "overall_summary": overall_summary,
        "chunk_summaries": chunk_summaries,
        "moments": deduped,
    }
    merged_trajectory = {
        "video_file": video_name,
        "sources_used": [f"transcript ({video_name})", "candidate_frames", f"time_windows ({len(chunk_pairs)} chunks)"],
        "sources_ignored": excluded_files,
        "key_decisions": key_decisions,
        "uncertainties": uncertainties,
        "moment_rationales": moment_rationales,
    }
    return merged_storyboard, merged_trajectory


def render_trajectory_md(title: str, traj: dict[str, Any]) -> str:
    lines = [
        f"# Trajectory Log — {html.unescape(title)}",
        "",
        "## Sources Used",
        *(f"- {s}" for s in traj.get("sources_used", [])),
        "",
        "## Sources Ignored",
        *(f"- {s}" for s in traj.get("sources_ignored", [])),
        "",
        "## Key Decisions",
        *(f"- {d}" for d in traj.get("key_decisions", [])),
        "",
        "## Uncertainties & Timing Notes",
        *(f"- {u}" for u in traj.get("uncertainties", [])),
        "",
        "## Moment Rationales",
        *(f"- `[{r['timestamp']}]` **{r['title']}** (`{r['frame_file'] or 'null'}`): {r['rationale']}" for r in traj.get("moment_rationales", [])),
        "",
    ]
    return "\n".join(lines)


def _brand_font_face_css() -> str:
    try:
        encoded = base64.b64encode(BRAND_FONT_PATH.read_bytes()).decode("ascii")
    except OSError:
        return ""
    return (
        "@font-face {\n"
        '      font-family: "JetBrains Mono";\n'
        f'      src: url("data:font/woff2;base64,{encoded}") format("woff2");\n'
        "      font-weight: 100 800;\n"
        "      font-style: normal;\n"
        "      font-display: swap;\n"
        "    }"
    )


def render_storyboard_html(storyboard: dict[str, Any], frames_rel_prefix: str, output_language: str = "en") -> str:
    lang = output_language if output_language in SUPPORTED_LANGUAGES else "en"
    ui = UI_TEXT[lang]
    category_labels = ui["categories"]

    title = html.escape(storyboard["video_title"])
    total = len(storyboard["moments"])
    cards: list[str] = []

    for idx, m in enumerate(storyboard["moments"], start=1):
        ts = html.escape(m["timestamp"])
        category_raw = str(m.get("category") or "Concept")
        cat = html.escape(category_labels.get(category_raw, category_raw))
        m_title = html.escape(m["title"])
        speech_text = str(m.get("speech_summary") or "")
        speech = html.escape(speech_text)
        raw_points = m.get("sub_points") or []
        if not isinstance(raw_points, list):
            raw_points = [raw_points]
        sub_points = [str(point).strip() for point in raw_points if str(point).strip()]

        summary_block = f'<p class="summary">{speech}</p>' if speech_text else ""
        if sub_points:
            if speech_text.strip() == " ".join(sub_points):
                summary_block = ""
            bullets = "".join(f"<li>{html.escape(point)}</li>" for point in sub_points)
            summary_block += f'<ul class="sub-points">{bullets}</ul>'

        if m["frame_file"]:
            frame_file = str(m["frame_file"]).replace("\\", "/")
            prefix = frames_rel_prefix.rstrip("/")
            if frame_file.startswith("frames/") and prefix.endswith("/frames"):
                frame_file = frame_file[len("frames/"):]
            src = html.escape(f"{prefix}/{frame_file}")
            visual = (
                f'<a class="frame-link" href="{src}" target="_blank" rel="noopener">'
                f'<img src="{src}" alt="{m_title}" loading="lazy" /></a>'
                f'<div class="cap">{html.escape(frame_file)}</div>'
            )
        else:
            visual = f'<div class="empty">{html.escape(ui["no_frame"])}</div>'

        cards.append(f"""
        <article class="card">
          <div class="text-col" contenteditable="true">
            <h2 class="card-title">{m_title}</h2>
            <div class="meta">
              <span class="badge">{cat}</span>
              <span class="ts">{ts}</span>
              <span class="idx">#{idx} / {total}</span>
            </div>
            {summary_block}
          </div>
          <div class="media-col">{visual}</div>
        </article>
        """)

    font_face_css = _brand_font_face_css()
    print_label = html.escape(ui["print"])
    hide_label = html.escape(ui["hide_images"])
    show_label = html.escape(ui["show_images"])

    return f"""<!DOCTYPE html>
<html lang="{lang}">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{title}</title>
  <style>
    {font_face_css}
    /* System Design tokens — source: system-design/DESIGN.md + system-design/brand.json */
    :root {{
      --brand-color-primary: #62d26f;
      --brand-color-primary-bg: #f0fff0;
      --brand-color-primary-border: #e9f7e9;
      --brand-color-primary-border-hover: #b9ebbc;
      --brand-color-primary-hover: #8cde93;
      --brand-color-primary-text: #1e5e2c;
      --brand-color-link: #e8834d;
      --brand-color-text: #1f1f1f;
      --brand-color-text-secondary: #595959;
      --brand-color-text-tertiary: #8c8c8c;
      --brand-color-border: #d9d9d9;
      --brand-color-border-strong: #dbdbdb;
      --brand-color-surface: #f5f5f5;
      --brand-color-bg-container: #ffffff;
      --brand-font-family: 'JetBrains Mono', system-ui, -apple-system, 'Segoe UI', 'Helvetica Neue', Arial, sans-serif;
      --brand-font-size: 14px;
      --brand-font-size-sm: 12px;
      --brand-font-size-heading-1: 38px;
      --brand-font-size-heading-3: 26px;
      --brand-font-size-heading-5: 18px;
      --brand-line-height: 1.5714285714285714;
      --brand-line-height-heading: 1.25;
      --brand-font-weight-strong: 600;
      --brand-size-xs: 8px;
      --brand-size-sm: 12px;
      --brand-size: 16px;
      --brand-size-md: 20px;
      --brand-size-lg: 24px;
      --brand-size-xl: 32px;
      --brand-border-radius: 8px;
      --brand-line-width: 1px;
      --brand-control-height: 32px;
      --brand-control-height-sm: 24px;
      --brand-motion-duration-mid: 0.2s;
      --brand-motion-ease-in-out: cubic-bezier(0.645, 0.045, 0.355, 1);
    }}
    * {{ box-sizing: border-box; }}
    html {{ background: var(--brand-color-bg-container); }}
    body {{
      margin: 0;
      font-family: var(--brand-font-family);
      font-size: var(--brand-font-size);
      line-height: var(--brand-line-height);
      background: var(--brand-color-bg-container);
      color: var(--brand-color-text);
      -webkit-font-smoothing: antialiased;
    }}
    header, main {{ max-width: 1240px; margin: 0 auto; padding: var(--brand-size-xl) var(--brand-size-lg); }}
    header {{
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: var(--brand-size-lg);
      border-bottom: var(--brand-line-width) solid var(--brand-color-border-strong);
      padding-bottom: var(--brand-size-lg);
    }}
    header h1 {{
      margin: 0;
      max-width: 880px;
      font-size: var(--brand-font-size-heading-3);
      line-height: var(--brand-line-height-heading);
      font-weight: 700;
      letter-spacing: -0.02em;
      overflow-wrap: anywhere;
    }}
    .toolbar {{ display: flex; flex-wrap: wrap; gap: var(--brand-size-xs); flex-shrink: 0; }}
    main {{
      display: flex;
      flex-direction: column;
      gap: var(--brand-size);
      padding-top: var(--brand-size-lg);
      padding-bottom: var(--brand-size-xl);
    }}
    .card {{
      display: grid;
      grid-template-columns: minmax(0, 1fr) minmax(0, 1.12fr);
      gap: var(--brand-size-lg);
      align-items: start;
      padding: var(--brand-size-lg);
      background: var(--brand-color-surface);
      border: var(--brand-line-width) solid var(--brand-color-border-strong);
      border-radius: var(--brand-border-radius);
    }}
    .text-col {{ min-width: 0; }}
    .card-title {{
      margin: 0 0 var(--brand-size-xs);
      font-size: var(--brand-font-size-heading-5);
      line-height: var(--brand-line-height-heading);
      font-weight: 700;
      color: var(--brand-color-text);
      overflow-wrap: anywhere;
    }}
    .meta {{
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: var(--brand-size-sm);
      margin: 0 0 var(--brand-size);
      font-size: var(--brand-font-size-sm);
      line-height: 1;
      color: var(--brand-color-text-secondary);
    }}
    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      height: var(--brand-control-height-sm);
      padding: 0 var(--brand-size-xs);
      border: var(--brand-line-width) solid var(--brand-color-border-strong);
      border-radius: 999px;
      background: var(--brand-color-bg-container);
      color: var(--brand-color-text-secondary);
      font-size: 11px;
      font-weight: var(--brand-font-weight-strong);
      letter-spacing: 0.02em;
      white-space: nowrap;
    }}
    .badge::before {{
      content: "";
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: var(--brand-color-primary);
      flex-shrink: 0;
    }}
    .ts {{ font-variant-numeric: tabular-nums; color: var(--brand-color-text-secondary); }}
    .idx {{ margin-left: auto; font-variant-numeric: tabular-nums; color: var(--brand-color-text-secondary); }}
    .summary {{ margin: 0; color: var(--brand-color-text); overflow-wrap: anywhere; }}
    .sub-points {{ margin: 0; padding-left: 20px; color: var(--brand-color-text); }}
    .summary + .sub-points {{ margin-top: var(--brand-size-sm); }}
    .sub-points li {{ margin: 0 0 var(--brand-size-xs); padding-left: 2px; overflow-wrap: anywhere; }}
    .sub-points li::marker {{ color: var(--brand-color-link); }}
    .sub-points li:last-child {{ margin-bottom: 0; }}
    .media-col {{ min-width: 0; }}
    .frame-link {{ display: block; }}
    .media-col img {{
      display: block;
      width: 100%;
      height: auto;
      border: var(--brand-line-width) solid var(--brand-color-border-strong);
      border-radius: var(--brand-border-radius);
      background: var(--brand-color-bg-container);
    }}
    .cap, .empty {{
      margin-top: var(--brand-size-xs);
      font-size: var(--brand-font-size-sm);
      color: var(--brand-color-text-secondary);
    }}
    .cap {{ overflow-wrap: anywhere; }}
    .empty {{
      padding: 36px var(--brand-size);
      text-align: center;
      color: var(--brand-color-text-secondary);
      border: var(--brand-line-width) dashed var(--brand-color-border-strong);
      border-radius: var(--brand-border-radius);
    }}
    button {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      height: var(--brand-control-height);
      padding: 0 var(--brand-size-sm);
      font-family: inherit;
      font-size: var(--brand-font-size-sm);
      font-weight: var(--brand-font-weight-strong);
      line-height: 1;
      white-space: nowrap;
      color: var(--brand-color-text);
      background: var(--brand-color-bg-container);
      border: var(--brand-line-width) solid var(--brand-color-border-strong);
      border-radius: var(--brand-border-radius);
      cursor: pointer;
      transition:
        background var(--brand-motion-duration-mid) var(--brand-motion-ease-in-out),
        border-color var(--brand-motion-duration-mid) var(--brand-motion-ease-in-out),
        color var(--brand-motion-duration-mid) var(--brand-motion-ease-in-out);
    }}
    button:hover {{ background: var(--brand-color-surface); }}
    button:focus-visible {{ outline: 2px solid var(--brand-color-primary); outline-offset: 2px; }}
    button.primary {{
      background: var(--brand-color-primary);
      border-color: var(--brand-color-primary);
      color: #000000;
    }}
    button.primary:hover {{ background: var(--brand-color-primary-hover); border-color: var(--brand-color-primary-hover); }}
    #toggle-media[aria-pressed="true"] {{
      background: var(--brand-color-primary-bg);
      border-color: var(--brand-color-primary-border-hover);
      color: var(--brand-color-primary-text);
    }}
    body.hide-media .card {{ grid-template-columns: minmax(0, 1fr); }}
    body.hide-media .text-col {{ max-width: 920px; }}
    body.hide-media .media-col {{ display: none; }}
    @media (max-width: 860px) {{
      header {{ flex-direction: column; align-items: stretch; }}
      .card {{ grid-template-columns: minmax(0, 1fr); }}
      .toolbar {{ justify-content: flex-start; }}
    }}
    @media (prefers-reduced-motion: reduce) {{
      button {{ transition: none; }}
    }}
    @media print {{
      body {{ background: #ffffff; color: #000000; }}
      header, main {{ max-width: none; padding: 0; }}
      header {{ border-bottom: var(--brand-line-width) solid var(--brand-color-border-strong); padding-bottom: var(--brand-size-sm); margin-bottom: var(--brand-size); }}
      .toolbar, button {{ display: none !important; }}
      .card {{
        background: #ffffff;
        border: var(--brand-line-width) solid var(--brand-color-border-strong);
        break-inside: avoid;
        page-break-inside: avoid;
      }}
      .card-title, .summary, .sub-points, .meta, .cap, .empty, .ts, .idx {{ color: #000000; }}
      .badge {{ background: #ffffff; color: #000000; border-color: var(--brand-color-border-strong); }}
      body.hide-media .media-col {{ display: none; }}
    }}
  </style>
</head>
<body>
  <header>
    <h1>{title}</h1>
    <div class="toolbar">
      <button id="toggle-media" type="button" aria-pressed="false" data-hide-label="{hide_label}" data-show-label="{show_label}">{hide_label}</button>
      <button type="button" class="primary" onclick="window.print()">{print_label}</button>
    </div>
  </header>
  <main>{''.join(cards)}</main>
  <script>
    (function () {{
      var btn = document.getElementById("toggle-media");
      if (!btn) return;
      var hideLabel = btn.getAttribute("data-hide-label") || "Hide images";
      var showLabel = btn.getAttribute("data-show-label") || "Show images";
      btn.addEventListener("click", function () {{
        var hidden = document.body.classList.toggle("hide-media");
        btn.setAttribute("aria-pressed", hidden ? "true" : "false");
        btn.textContent = hidden ? showLabel : hideLabel;
      }});
    }})();
  </script>
</body>
</html>
"""


def run_single_shot(
    stem: str,
    video_name: str,
    frames_dir: Path,
    v_dir: Path,
    excluded_files: list[str],
    transcript: list[dict],
    frames: list[dict],
    valid_frames: set[str],
    base_instructions: str,
    model: str | None,
    attach: str | None,
    max_retries: int,
    output_language: str = "en",
    reporter: Reporter | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    reporter = reporter or Reporter()
    last_err: str | None = None
    for attempt in range(max_retries + 1):
        check_cancelled(cancel_event, "before single-shot attempt")
        prompt = build_agent_prompt(
            base_instructions=base_instructions,
            video_name=video_name,
            frames_dir=frames_dir,
            excluded_files=excluded_files,
            transcript=transcript,
            frames=frames,
            window_info=None,
            repair_error=last_err,
            output_language=output_language,
        )
        reporter.log(
            f"[{stem}] Single-shot OpenCode (attempt {attempt + 1}/{max_retries + 1})...",
            event="single_shot_attempt",
            video_file=video_name,
            attempt=attempt + 1,
            max_attempts=max_retries + 1,
        )
        try:
            raw = invoke_opencode(prompt, run_dir=v_dir, workdir=Path.cwd(), model=model, attach=attach)
            (v_dir / f"raw_attempt_{attempt}.txt").write_text(raw, encoding="utf-8")
            parsed = extract_json_object(raw)
            result = validate_and_split(
                parsed=parsed,
                valid_frames=valid_frames,
                fallback_title=stem,
                video_name=video_name,
                excluded_files=excluded_files,
            )
            reporter.event(
                "single_shot_completed",
                video_file=video_name,
                moments=len(result[0]["moments"]),
            )
            return result
        except (FileNotFoundError, PipelineCancelled):
            raise
        except Exception as exc:
            last_err = str(exc)
            reporter.log(
                f"[{stem}] Single-shot failed on attempt {attempt + 1}: {last_err}",
                event="single_shot_failed",
                video_file=video_name,
                attempt=attempt + 1,
                error=last_err,
            )
    raise RuntimeError(last_err or "Single-shot OpenCode failed.")


def run_chunked(
    stem: str,
    video_name: str,
    frames_dir: Path,
    v_dir: Path,
    excluded_files: list[str],
    transcript: list[dict],
    frames: list[dict],
    valid_frames: set[str],
    base_instructions: str,
    chunk_sec: float,
    overlap_sec: float,
    model: str | None,
    attach: str | None,
    max_retries: int,
    output_language: str = "en",
    force_rechunk: bool = False,
    reporter: Reporter | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    reporter = reporter or Reporter()
    duration = estimate_duration(transcript, frames)
    windows = build_time_windows(duration, chunk_sec=chunk_sec, overlap_sec=overlap_sec)
    chunks_dir = v_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    language = output_language if output_language in SUPPORTED_LANGUAGES else "en"
    prompt_sha = hashlib.sha256(base_instructions.encode("utf-8")).hexdigest()

    reporter.log(
        f"[{stem}] Processing {len(windows)} time window(s) (~{duration:.0f}s total, chunk={chunk_sec}s, overlap={overlap_sec}s)...",
        event="chunk_plan",
        video_file=video_name,
        total_windows=len(windows),
        duration_sec=round(duration, 2),
        chunk_sec=chunk_sec,
        overlap_sec=overlap_sec,
    )
    chunk_pairs: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    for idx, (w_start, w_end) in enumerate(windows, start=1):
        # duration <= 0 produces an open-ended window; keep labels/prompt values finite.
        end_for_label = w_end if math.isfinite(w_end) else max(duration, w_start)
        label = f"chunk_{idx:02d}_{format_mmss(w_start).replace(':', '')}-{format_mmss(end_for_label).replace(':', '')}"
        check_cancelled(cancel_event, f"before {label}")
        cached_parsed = chunks_dir / f"{label}.json"
        cached_meta = chunks_dir / f"{label}.meta.json"

        win_transcript, win_frames = slice_for_window(transcript, frames, w_start, w_end)
        if not win_transcript and not win_frames:
            reporter.log(
                f"[{stem}] Skipping empty {label}.",
                event="chunk_skipped",
                video_file=video_name,
                chunk=label,
            )
            continue

        fingerprint = chunk_fingerprint(
            base_instructions=base_instructions,
            output_language=language,
            model=model,
            win_start=w_start,
            win_end=w_end,
            win_transcript=win_transcript,
            win_frames=win_frames,
        )

        if not force_rechunk and cached_parsed.exists():
            cache_hit = False
            try:
                meta = json.loads(cached_meta.read_text(encoding="utf-8"))
                cache_hit = meta.get("fingerprint") == fingerprint
            except (OSError, json.JSONDecodeError):
                cache_hit = False

            if cache_hit:
                try:
                    parsed_cached = json.loads(cached_parsed.read_text(encoding="utf-8"))
                    sb_cached, tr_cached = validate_and_split(
                        parsed=parsed_cached,
                        valid_frames=valid_frames,
                        fallback_title=stem,
                        video_name=video_name,
                        excluded_files=excluded_files,
                    )
                    chunk_pairs.append((label, sb_cached, tr_cached))
                    reporter.log(
                        f"[{stem}] Reused cached {label} ({len(sb_cached['moments'])} moments).",
                        event="chunk_reused",
                        video_file=video_name,
                        chunk=label,
                        moments=len(sb_cached["moments"]),
                    )
                    continue
                except Exception as exc:
                    reporter.log(
                        f"[{stem}] Cached {label} invalid ({exc}); regenerating.",
                        event="chunk_cache_invalid",
                        video_file=video_name,
                        chunk=label,
                        error=str(exc),
                    )
            else:
                reporter.log(
                    f"[{stem}] Cache stale for {label} (prompt/language/model/window/input changed); regenerating.",
                    event="chunk_cache_stale",
                    video_file=video_name,
                    chunk=label,
                )
        elif force_rechunk and cached_parsed.exists():
            reporter.log(
                f"[{stem}] --force-rechunk: ignoring cached {label}.",
                event="chunk_force_rechunk",
                video_file=video_name,
                chunk=label,
            )

        win_info = {
            "chunk_index": idx,
            "total_chunks": len(windows),
            "start_sec": w_start,
            "end_sec": end_for_label,
            "window_label": f"{format_mmss(w_start)} - {format_mmss(end_for_label)}",
        }
        last_err: str | None = None
        sb: dict[str, Any] | None = None
        tr: dict[str, Any] | None = None
        parsed: dict[str, Any] | None = None

        for attempt in range(max_retries + 1):
            check_cancelled(cancel_event, f"before {label} attempt {attempt + 1}")
            prompt = build_agent_prompt(
                base_instructions=base_instructions,
                video_name=video_name,
                frames_dir=frames_dir,
                excluded_files=excluded_files,
                transcript=win_transcript,
                frames=win_frames,
                window_info=win_info,
                repair_error=last_err,
                output_language=language,
            )
            reporter.log(
                f"[{stem}] {label} ({win_info['window_label']}) attempt {attempt + 1}/{max_retries + 1}...",
                event="chunk_attempt",
                video_file=video_name,
                chunk=label,
                attempt=attempt + 1,
                max_attempts=max_retries + 1,
                window_label=win_info["window_label"],
            )
            try:
                raw = invoke_opencode(prompt, run_dir=chunks_dir, workdir=Path.cwd(), model=model, attach=attach)
                (chunks_dir / f"{label}_raw_attempt_{attempt}.txt").write_text(raw, encoding="utf-8")
                parsed = extract_json_object(raw)
                sb, tr = validate_and_split(
                    parsed=parsed,
                    valid_frames=valid_frames,
                    fallback_title=stem,
                    video_name=video_name,
                    excluded_files=excluded_files,
                )
                break
            except (FileNotFoundError, PipelineCancelled):
                raise
            except Exception as exc:
                last_err = str(exc)
                reporter.log(
                    f"[{stem}] {label} attempt {attempt + 1} failed: {last_err}",
                    event="chunk_attempt_failed",
                    video_file=video_name,
                    chunk=label,
                    attempt=attempt + 1,
                    error=last_err,
                )

        if sb is None or tr is None or parsed is None:
            raise RuntimeError(f"[{stem}] Failed on {label}: {last_err}")

        cached_parsed.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
        cache_meta = {
            "cache_version": CHUNK_CACHE_VERSION,
            "pipeline_version": PIPELINE_VERSION,
            "fingerprint": fingerprint,
            "prompt_sha256": prompt_sha,
            "output_language": language,
            "model": model,
            "window": {
                "label": label,
                "start_sec": w_start,
                "end_sec": end_for_label,
                "window_label": win_info["window_label"],
            },
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        cached_meta.write_text(json.dumps(cache_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        chunk_pairs.append((label, sb, tr))
        reporter.event(
            "chunk_completed",
            video_file=video_name,
            chunk=label,
            moments=len(sb["moments"]),
            window_label=win_info["window_label"],
        )

    return merge_chunk_results(
        chunk_pairs=chunk_pairs,
        fallback_title=stem,
        video_name=video_name,
        excluded_files=excluded_files,
    )


def process_video(
    video_path: Path,
    excluded_files: list[str],
    work_root: Path,
    output_root: Path,
    base_instructions: str,
    whisper_model: str,
    device: str,
    sample_fps: float,
    hash_threshold: int,
    max_width: int,
    model: str | None,
    attach: str | None,
    skip_prep: bool,
    chunk_mode: str = "auto",
    chunk_threshold_sec: float = 900.0,
    chunk_sec: float = 600.0,
    overlap_sec: float = 20.0,
    max_retries: int = 2,
    output_language: str = "en",
    force_rechunk: bool = False,
    emit: EventCallback | None = None,
    cancel_event: threading.Event | None = None,
    events_jsonl: bool = False,
    quiet: bool = False,
) -> dict[str, Any]:
    reporter = Reporter(emit=emit, jsonl=events_jsonl, quiet=quiet)
    started_at = datetime.now()
    stem = video_path.stem
    language = output_language if output_language in SUPPORTED_LANGUAGES else "en"
    reporter.event(
        "run_started",
        video_file=video_path.name,
        stem=stem,
        output_language=language,
        chunk_mode=chunk_mode,
        force_rechunk=force_rechunk,
    )

    try:
        check_cancelled(cancel_event, "before preparation")
        v_dir = work_root / stem
        frames_dir = v_dir / "frames"
        wav_path = v_dir / "audio.wav"
        transcript_path = v_dir / "transcript.json"
        frames_json_path = v_dir / "candidate_frames.json"
        v_dir.mkdir(parents=True, exist_ok=True)
        output_root.mkdir(parents=True, exist_ok=True)

        if skip_prep and transcript_path.exists() and frames_json_path.exists():
            transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
            frames = json.loads(frames_json_path.read_text(encoding="utf-8"))
            reporter.log(
                f"[{stem}] Reusing cached transcript & {len(frames)} frames.",
                event="prep_reused",
                video_file=video_path.name,
                transcript_segments=len(transcript),
                frames=len(frames),
            )
        else:
            reporter.log(
                f"[{stem}] Extracting audio & deduplicated frames (fps={sample_fps}, diff>={hash_threshold})...",
                event="prep_started",
                video_file=video_path.name,
                sample_fps=sample_fps,
                hash_threshold=hash_threshold,
            )
            extract_audio(video_path, wav_path)
            check_cancelled(cancel_event, "after audio extraction")
            frames = extract_candidate_frames(video_path, frames_dir, sample_fps=sample_fps, hash_threshold=hash_threshold, max_width=max_width)
            reporter.log(
                f"[{stem}] Transcribing audio with faster-whisper ({whisper_model}, {device})...",
                event="transcribe_started",
                video_file=video_path.name,
                whisper_model=whisper_model,
                device=device,
            )
            transcript = transcribe_audio(wav_path, model_size=whisper_model, device=device)
            check_cancelled(cancel_event, "after transcription")
            transcript_path.write_text(json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8")
            frames_json_path.write_text(json.dumps(frames, ensure_ascii=False, indent=2), encoding="utf-8")
            reporter.event(
                "prep_completed",
                video_file=video_path.name,
                transcript_segments=len(transcript),
                frames=len(frames),
            )

        valid_frames = {f["file"] for f in frames}
        duration = estimate_duration(transcript, frames)
        use_chunks_initially = (chunk_mode == "on") or (chunk_mode == "auto" and duration >= chunk_threshold_sec)

        check_cancelled(cancel_event, "before synthesis")
        if use_chunks_initially:
            storyboard, trajectory = run_chunked(
                stem=stem,
                video_name=video_path.name,
                frames_dir=frames_dir,
                v_dir=v_dir,
                excluded_files=excluded_files,
                transcript=transcript,
                frames=frames,
                valid_frames=valid_frames,
                base_instructions=base_instructions,
                chunk_sec=chunk_sec,
                overlap_sec=overlap_sec,
                model=model,
                attach=attach,
                max_retries=max_retries,
                output_language=language,
                force_rechunk=force_rechunk,
                reporter=reporter,
                cancel_event=cancel_event,
            )
        else:
            try:
                storyboard, trajectory = run_single_shot(
                    stem=stem,
                    video_name=video_path.name,
                    frames_dir=frames_dir,
                    v_dir=v_dir,
                    excluded_files=excluded_files,
                    transcript=transcript,
                    frames=frames,
                    valid_frames=valid_frames,
                    base_instructions=base_instructions,
                    model=model,
                    attach=attach,
                    max_retries=max_retries,
                    output_language=language,
                    reporter=reporter,
                    cancel_event=cancel_event,
                )
            except (FileNotFoundError, PipelineCancelled):
                raise
            except Exception as exc:
                if chunk_mode == "off":
                    raise RuntimeError(f"[{stem}] Could not produce valid storyboard JSON: {exc}") from exc
                reporter.log(
                    f"[{stem}] Single-shot failed ({exc}); falling back to time-window chunking...",
                    event="fallback_to_chunking",
                    video_file=video_path.name,
                    reason=str(exc),
                )
                storyboard, trajectory = run_chunked(
                    stem=stem,
                    video_name=video_path.name,
                    frames_dir=frames_dir,
                    v_dir=v_dir,
                    excluded_files=excluded_files,
                    transcript=transcript,
                    frames=frames,
                    valid_frames=valid_frames,
                    base_instructions=base_instructions,
                    chunk_sec=chunk_sec,
                    overlap_sec=overlap_sec,
                    model=model,
                    attach=attach,
                    max_retries=max_retries,
                    output_language=language,
                    force_rechunk=force_rechunk,
                    reporter=reporter,
                    cancel_event=cancel_event,
                )

        trajectory["pipeline_version"] = PIPELINE_VERSION
        trajectory["output_language"] = language
        trajectory["prompt_sha256"] = hashlib.sha256(base_instructions.encode("utf-8")).hexdigest()
        trajectory["model"] = model
        trajectory["chunk_mode"] = chunk_mode

        storyboard_path = v_dir / "storyboard.json"
        trajectory_path = v_dir / "trajectory.json"
        storyboard_path.write_text(json.dumps(storyboard, ensure_ascii=False, indent=2), encoding="utf-8")
        trajectory_path.write_text(json.dumps(trajectory, ensure_ascii=False, indent=2), encoding="utf-8")
        (v_dir / "trajectory.md").write_text(render_trajectory_md(storyboard["video_title"], trajectory), encoding="utf-8")

        out_html = output_root / f"{stem}.html"
        try:
            frames_rel_prefix = Path(os.path.relpath(frames_dir.resolve(), output_root.resolve())).as_posix()
        except ValueError:
            # Different drives on Windows: fall back to an absolute file URI.
            frames_rel_prefix = frames_dir.resolve().as_uri()
        out_html.write_text(
            render_storyboard_html(storyboard, frames_rel_prefix=frames_rel_prefix, output_language=language),
            encoding="utf-8",
        )

        result = {
            "video_file": video_path.name,
            "stem": stem,
            "html_path": str(out_html),
            "storyboard_path": str(storyboard_path),
            "trajectory_path": str(trajectory_path),
            "moments": len(storyboard["moments"]),
            "output_language": language,
        }
        elapsed = round((datetime.now() - started_at).total_seconds(), 2)
        reporter.event(
            "artifacts_written",
            video_file=video_path.name,
            stem=stem,
            html_path=str(out_html),
            storyboard_path=str(storyboard_path),
            trajectory_path=str(trajectory_path),
            moments=len(storyboard["moments"]),
        )
        reporter.log(
            f"[{stem}] Done -> {out_html} ({len(storyboard['moments'])} moments) [{language}]",
            event="run_completed",
            video_file=video_path.name,
            stem=stem,
            html_path=str(out_html),
            moments=len(storyboard["moments"]),
            output_language=language,
            elapsed_sec=elapsed,
        )
        return result
    except PipelineCancelled as exc:
        reporter.event("run_cancelled", video_file=video_path.name, stem=stem, reason=str(exc))
        raise
    except Exception as exc:
        reporter.event("run_failed", video_file=video_path.name, stem=stem, error=str(exc))
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description="Turn technical videos and screenshots into visual storyboards and clean knowledge notes (Python + OpenCode CLI).")
    parser.add_argument("--inputs-dir", "--videos-dir", dest="inputs_dir", type=Path, default=Path("videos"), help="Folder containing input videos and/or images.")
    parser.add_argument("--input-type", default="auto", choices=["auto", "video", "image"], help="Input kind to process (auto-detect from extensions by default).")
    parser.add_argument("--excluded-dir", type=Path, default=Path("excluded"))
    parser.add_argument("--work-dir", type=Path, default=Path("work"))
    parser.add_argument("--output-dir", type=Path, default=Path("output"))
    parser.add_argument("--prompt-file", type=Path, default=Path("prompts/agent_final.md"), help="Prompt file for video storyboard extraction.")
    parser.add_argument("--image-prompt-file", type=Path, default=Path("prompts/screenshot_final.md"), help="Prompt file for screenshot/image note extraction (pass 1 of bundles too).")
    parser.add_argument("--bundle-prompt-file", type=Path, default=Path("prompts/bundle_final.md"), help="Prompt file for bundle pass-2 coherence/merge synthesis.")
    parser.add_argument("--batch-mode", default="per-file", choices=["per-file", "bundle"], help="per-file: process every image individually (recursive). bundle: each immediate subfolder is one image bundle; loose top-level images/videos stay individual.")
    parser.add_argument("--output-format", default="auto", choices=["auto", "md"], help="Output format: auto (video -> HTML, image/bundle -> Markdown) or md (image/bundle only in M2).")
    parser.add_argument("--filename-mode", default="content", choices=list(FILENAME_MODES), help="Output filenames for image notes/bundles: content (title-based slug) or source (original stem). Video HTML always uses the video stem.")
    parser.add_argument("--slug-max-length", type=int, default=DEFAULT_SLUG_MAX_LENGTH, help="Maximum length for content-based output filename slugs.")
    parser.add_argument("--whisper-model", default="base")
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    parser.add_argument("--sample-fps", type=float, default=1.0)
    parser.add_argument("--hash-threshold", type=int, default=5)
    parser.add_argument("--max-width", type=int, default=1280)
    parser.add_argument("--chunk-mode", default="auto", choices=["auto", "on", "off"])
    parser.add_argument("--chunk-threshold-seconds", type=float, default=900.0, help="Auto-chunk videos at or above this duration.")
    parser.add_argument("--chunk-seconds", type=float, default=600.0, help="Window length in seconds when chunking.")
    parser.add_argument("--chunk-overlap-seconds", type=float, default=20.0, help="Overlap in seconds between adjacent windows.")
    parser.add_argument(
        "--output-language", "--language",
        dest="output_language",
        default="en",
        choices=list(SUPPORTED_LANGUAGES),
        help="Language for generated storyboard text and HTML labels (en = English, es = Spanish).",
    )
    parser.add_argument("--model", default=None)
    parser.add_argument("--attach", "--server", dest="attach", default=None, help="Optional running OpenCode server URL (passed as --server).")
    parser.add_argument("--skip-prep", action="store_true", help="Reuse existing transcript.json and candidate_frames.json (video only)")
    parser.add_argument("--force-rechunk", action="store_true", help="Ignore cached chunk JSON and regenerate every time window.")
    parser.add_argument("--events-jsonl", action="store_true", help="Emit structured progress events as JSON lines on stdout (human logs suppressed).")
    args = parser.parse_args()

    if args.sample_fps <= 0:
        parser.error("--sample-fps must be greater than 0")
    if args.max_width <= 0:
        parser.error("--max-width must be greater than 0")
    if args.hash_threshold < 0:
        parser.error("--hash-threshold must be >= 0")
    if args.slug_max_length <= 0:
        parser.error("--slug-max-length must be greater than 0")
    if args.chunk_threshold_seconds <= 0:
        parser.error("--chunk-threshold-seconds must be greater than 0")
    if args.chunk_seconds <= 0:
        parser.error("--chunk-seconds must be greater than 0")
    if args.chunk_overlap_seconds < 0:
        parser.error("--chunk-overlap-seconds must be >= 0")
    if args.chunk_seconds <= args.chunk_overlap_seconds:
        parser.error("--chunk-seconds must be greater than --chunk-overlap-seconds")

    inputs_dir = args.inputs_dir
    if not inputs_dir.is_dir():
        print(f"Missing inputs directory: {inputs_dir}", file=sys.stderr)
        sys.exit(1)

    videos = (
        sorted(p for p in inputs_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS)
        if args.input_type in ("auto", "video") else []
    )

    bundle_dirs: list[Path] = []
    if args.input_type in ("auto", "image"):
        if args.batch_mode == "bundle":
            loose_images = list_images(inputs_dir, recursive=False)
            bundle_dirs = sorted(p for p in inputs_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
        else:
            loose_images = list_images(inputs_dir, recursive=True)
    else:
        loose_images = []

    bundle_targets: list[tuple[Path, list[str]]] = []
    bundle_video_only: list[tuple[Path, list[str]]] = []
    for bdir in bundle_dirs:
        has_images = bool(list_images(bdir, recursive=True))
        nested_videos = sorted(
            p.relative_to(bdir).as_posix()
            for p in bdir.rglob("*")
            if p.is_file() and p.suffix.lower() in VIDEO_EXTS
        )
        if has_images:
            bundle_targets.append((bdir, nested_videos))
        elif nested_videos:
            bundle_video_only.append((bdir, nested_videos))

    if not videos and not loose_images and not bundle_targets and not bundle_video_only:
        if args.input_type == "video":
            print(f"No videos found in {inputs_dir}")
        elif args.input_type == "image":
            print(f"No images found in {inputs_dir}")
        else:
            print(f"No videos or images found in {inputs_dir}")
        return

    if args.output_format == "md" and videos:
        print("Markdown output is only supported for image and bundle inputs; video output is HTML.", file=sys.stderr)
        sys.exit(1)

    if videos:
        if not args.prompt_file.is_file():
            print(f"Missing prompt file: {args.prompt_file}", file=sys.stderr)
            sys.exit(1)
        if not args.skip_prep and shutil.which("ffmpeg") is None:
            print("Could not find 'ffmpeg' on PATH. Install ffmpeg or use --skip-prep with cached inputs.", file=sys.stderr)
            sys.exit(1)

    needs_image_prompt = bool(loose_images) or bool(bundle_targets)
    if needs_image_prompt and not args.image_prompt_file.is_file():
        print(f"Missing image prompt file: {args.image_prompt_file}", file=sys.stderr)
        sys.exit(1)
    if bundle_targets and not args.bundle_prompt_file.is_file():
        print(f"Missing bundle prompt file: {args.bundle_prompt_file}", file=sys.stderr)
        sys.exit(1)

    if videos:
        excluded_files = (
            sorted(p.name for p in args.excluded_dir.iterdir() if p.is_file())
            if args.excluded_dir.is_dir() else []
        )
        base_instructions = args.prompt_file.read_text(encoding="utf-8")
        for vid in videos:
            process_video(
                video_path=vid,
                excluded_files=excluded_files,
                work_root=args.work_dir,
                output_root=args.output_dir,
                base_instructions=base_instructions,
                whisper_model=args.whisper_model,
                device=args.device,
                sample_fps=args.sample_fps,
                hash_threshold=args.hash_threshold,
                max_width=args.max_width,
                model=args.model,
                attach=args.attach,
                skip_prep=args.skip_prep,
                chunk_mode=args.chunk_mode,
                chunk_threshold_sec=args.chunk_threshold_seconds,
                chunk_sec=args.chunk_seconds,
                overlap_sec=args.chunk_overlap_seconds,
                output_language=args.output_language,
                force_rechunk=args.force_rechunk,
                events_jsonl=args.events_jsonl,
            )

    if loose_images:
        image_instructions = args.image_prompt_file.read_text(encoding="utf-8")
        run_image_inputs(
            loose_images,
            source_root=inputs_dir,
            work_root=args.work_dir,
            output_root=args.output_dir,
            base_instructions=image_instructions,
            output_language=args.output_language,
            model=args.model,
            attach=args.attach,
            max_width=args.max_width,
            hash_threshold=args.hash_threshold,
            max_retries=2,
            force_rechunk=args.force_rechunk,
            filename_mode=args.filename_mode,
            slug_max_length=args.slug_max_length,
            events_jsonl=args.events_jsonl,
        )

    if bundle_targets or bundle_video_only:
        main_reporter = Reporter(jsonl=args.events_jsonl)
        for bdir, nested_videos in bundle_video_only:
            main_reporter.log(
                f"[bundle] Skipping {bdir.name}: no images found (video files inside bundles are not supported in M2).",
                event="bundle_unsupported_input",
                kind="image_bundle",
                bundle=bdir.name,
                ignored_files=nested_videos,
            )
        if bundle_targets:
            image_instructions = args.image_prompt_file.read_text(encoding="utf-8")
            bundle_instructions = args.bundle_prompt_file.read_text(encoding="utf-8")
            for bdir, nested_videos in bundle_targets:
                if nested_videos:
                    main_reporter.log(
                        f"[bundle] {bdir.name}: ignoring {len(nested_videos)} video file(s) inside bundle (images-only bundles in M2).",
                        event="bundle_unsupported_input",
                        kind="image_bundle",
                        bundle=bdir.name,
                        ignored_files=nested_videos,
                    )
                run_bundle_job(
                    bdir,
                    bundle_name=bdir.name,
                    work_root=args.work_dir,
                    output_root=args.output_dir,
                    image_instructions=image_instructions,
                    bundle_instructions=bundle_instructions,
                    output_language=args.output_language,
                    model=args.model,
                    attach=args.attach,
                    max_width=args.max_width,
                    hash_threshold=args.hash_threshold,
                    max_retries=2,
                    force_rechunk=args.force_rechunk,
                    filename_mode=args.filename_mode,
                    slug_max_length=args.slug_max_length,
                    events_jsonl=args.events_jsonl,
                )


if __name__ == "__main__":
    main()
