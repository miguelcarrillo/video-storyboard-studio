import argparse
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import imagehash
from faster_whisper import WhisperModel
from PIL import Image

VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".avi"}

ALLOWED_CATEGORIES = {
    "Concept",
    "Definition",
    "Process/Workflow",
    "Instructions",
    "Pitfall",
    "Comparison",
    "Reference/Bibliography",
    "Diagram",
}


def run_cmd(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def format_mmss(sec: float) -> str:
    total = max(0, int(round(sec)))
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def parse_finite_float(value: object, default: float = 0.0) -> float:
    """Convert a JSON value to a finite float without passing unknown types to float()."""
    if not isinstance(value, (int, float, str)):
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


def invoke_opencode(prompt_text: str, run_dir: Path, workdir: Path, model: str | None, attach: str | None) -> str:
    exe = shutil.which("opencode")
    if not exe:
        raise FileNotFoundError("Could not find 'opencode' on PATH.")

    run_dir.mkdir(parents=True, exist_ok=True)
    prompt_file = run_dir / "prompt_current.md"
    prompt_file.write_text(prompt_text, encoding="utf-8")

    instruction = f"Read and follow all instructions in {prompt_file.resolve()}"
    args = ["run", "--format", "default"]
    if model:
        args.extend(["--model", model])
    if attach:
        # The current OpenCode CLI exposes the server URL as --server (formerly --attach).
        args.extend(["--server", attach])
    args.append(instruction)

    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        inner = subprocess.list2cmdline([exe, *args])
        comspec = os.environ.get("ComSpec", "cmd.exe")
        cmd: list[str] | str = f'"{comspec}" /d /s /c "{inner}"'
    else:
        cmd = [exe, *args]

    res = subprocess.run(
        cmd,
        cwd=str(workdir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        raise RuntimeError(f"opencode run failed (exit {res.returncode}):\n{res.stderr or res.stdout}")
    return res.stdout


def extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.lstrip("\ufeff").strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)

    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        last_error: json.JSONDecodeError | None = exc
    else:
        if isinstance(value, dict):
            return value
        raise ValueError("Expected a JSON object at the top level.")

    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", cleaned):
        try:
            value, _ = decoder.raw_decode(cleaned, match.start())
        except json.JSONDecodeError as exc:
            last_error = exc
            continue
        if isinstance(value, dict):
            return value

    if last_error is not None:
        raise last_error
    raise ValueError("No JSON object found in response.")


def normalize_category(raw_cat: object) -> str:
    if isinstance(raw_cat, str):
        for allowed in ALLOWED_CATEGORIES:
            if raw_cat.strip().lower() == allowed.lower():
                return allowed
    return "Concept"


def build_agent_prompt(
    base_instructions: str,
    video_name: str,
    frames_dir: Path,
    excluded_files: list[str],
    transcript: list[dict],
    frames: list[dict],
    window_info: dict | None = None,
    repair_error: str | None = None,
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
        f"{base_instructions}\n{window_rule}{repair_block}\n"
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


def merge_chunk_results(
    chunk_pairs: list[tuple[str, dict[str, Any], dict[str, Any]]],
    fallback_title: str,
    video_name: str,
    excluded_files: list[str],
    dedup_window_sec: float = 8.0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    video_title = fallback_title
    summaries: list[str] = []
    all_moments: list[dict[str, Any]] = []

    key_decisions: list[str] = []
    uncertainties: list[str] = []
    moment_rationales: list[dict[str, Any]] = []

    for label, sb, tr in chunk_pairs:
        if sb.get("video_title") and video_title == fallback_title:
            video_title = sb["video_title"]
        if sb.get("overall_summary"):
            summaries.append(f"[{label}] {sb['overall_summary'].strip()}")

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

    merged_storyboard = {
        "video_title": video_title,
        "overall_summary": " ".join(summaries).strip(),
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


def render_storyboard_html(storyboard: dict[str, Any], frames_rel_prefix: str) -> str:
    title = html.escape(storyboard["video_title"])
    summary = html.escape(storyboard["overall_summary"])
    total = len(storyboard["moments"])
    cards: list[str] = []

    for idx, m in enumerate(storyboard["moments"], start=1):
        ts = html.escape(m["timestamp"])
        cat = html.escape(m["category"])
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
                f'<a href="{src}" target="_blank" rel="noopener"><img src="{src}" alt="{m_title}" loading="lazy" /></a>'
                f'<div class="cap">{ts} • {html.escape(frame_file)}</div>'
            )
        else:
            visual = '<div class="empty">No distinct frame selected</div>'

        cards.append(f"""
        <article class="card">
          <div class="text-col" contenteditable="true">
            <div class="meta">
              <span class="badge">{cat}</span>
              <span class="ts">{ts}</span>
              <span class="idx">#{idx} / {total}</span>
            </div>
            <h2>{m_title}</h2>
            {summary_block}
          </div>
          <div class="media-col">{visual}</div>
        </article>
        """)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>{title}</title>
  <style>
    :root {{
      --bg: #0f1115;
      --surface: #171a21;
      --border: #282d37;
      --text: #e6e9ef;
      --muted: #9aa3b2;
      --accent: #6aa6ff;
    }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; font-family: system-ui, -apple-system, Segoe UI, sans-serif; background: var(--bg); color: var(--text); }}
    header, main {{ max-width: 1240px; margin: 0 auto; padding: 24px 20px; }}
    header {{ border-bottom: 1px solid var(--border); }}
    h1 {{ margin: 0 0 8px; font-size: 1.5rem; }}
    .lead {{ margin: 0 0 12px; color: var(--muted); line-height: 1.5; }}
    main {{ display: flex; flex-direction: column; gap: 16px; }}
    .card {{ display: grid; grid-template-columns: 1fr 1.15fr; gap: 22px; background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 18px; align-items: start; }}
    .meta {{ display: flex; align-items: center; gap: 10px; font-size: 0.78rem; color: var(--muted); margin-bottom: 8px; }}
    .badge {{ background: rgba(106, 166, 255, 0.14); color: var(--accent); padding: 2px 8px; border-radius: 999px; font-weight: 600; }}
    .ts {{ font-variant-numeric: tabular-nums; }}
    .idx {{ margin-left: auto; }}
    h2 {{ margin: 0 0 10px; font-size: 1.15rem; line-height: 1.35; }}
    .summary {{ margin: 0; line-height: 1.55; color: var(--text); }}
    .sub-points {{ margin: 0; padding-left: 1.2em; line-height: 1.55; color: var(--text); }}
    .summary + .sub-points {{ margin-top: 10px; }}
    .sub-points li {{ margin: 0 0 4px; }}
    .sub-points li:last-child {{ margin-bottom: 0; }}
    img {{ width: 100%; height: auto; border-radius: 6px; display: block; }}
    .cap, .empty {{ margin-top: 6px; font-size: 0.78rem; color: var(--muted); }}
    .empty {{ padding: 36px 16px; text-align: center; border: 1px dashed var(--border); border-radius: 6px; }}
    button {{ padding: 6px 12px; border-radius: 6px; border: 1px solid var(--border); background: var(--surface); color: var(--text); cursor: pointer; }}
    @media (max-width: 860px) {{ .card {{ grid-template-columns: 1fr; }} }}
    @media print {{
      body {{ background: #fff; color: #000; }}
      header {{ border-color: #ccc; }}
      button {{ display: none; }}
      .card {{ background: #fff; border-color: #ccc; break-inside: avoid; }}
      .lead, .summary, .sub-points, .meta, .cap, .empty, .ts {{ color: #000; }}
      .badge {{ background: #eee; color: #000; }}
    }}
  </style>
</head>
<body>
  <header>
    <h1>{title}</h1>
    <p class="lead" contenteditable="true">{summary}</p>
    <button onclick="window.print()">Print / Save PDF</button>
  </header>
  <main>{''.join(cards)}</main>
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
) -> tuple[dict[str, Any], dict[str, Any]]:
    last_err: str | None = None
    for attempt in range(max_retries + 1):
        prompt = build_agent_prompt(
            base_instructions=base_instructions,
            video_name=video_name,
            frames_dir=frames_dir,
            excluded_files=excluded_files,
            transcript=transcript,
            frames=frames,
            window_info=None,
            repair_error=last_err,
        )
        print(f"[{stem}] Single-shot OpenCode (attempt {attempt + 1}/{max_retries + 1})...")
        try:
            raw = invoke_opencode(prompt, run_dir=v_dir, workdir=Path.cwd(), model=model, attach=attach)
            (v_dir / f"raw_attempt_{attempt}.txt").write_text(raw, encoding="utf-8")
            parsed = extract_json_object(raw)
            return validate_and_split(
                parsed=parsed,
                valid_frames=valid_frames,
                fallback_title=stem,
                video_name=video_name,
                excluded_files=excluded_files,
            )
        except FileNotFoundError:
            raise
        except Exception as exc:
            last_err = str(exc)
            print(f"[{stem}] Single-shot failed on attempt {attempt + 1}: {last_err}")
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
) -> tuple[dict[str, Any], dict[str, Any]]:
    duration = estimate_duration(transcript, frames)
    windows = build_time_windows(duration, chunk_sec=chunk_sec, overlap_sec=overlap_sec)
    chunks_dir = v_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)

    print(f"[{stem}] Processing {len(windows)} time window(s) (~{duration:.0f}s total, chunk={chunk_sec}s, overlap={overlap_sec}s)...")
    chunk_pairs: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    for idx, (w_start, w_end) in enumerate(windows, start=1):
        # duration <= 0 produces an open-ended window; keep labels/prompt values finite.
        end_for_label = w_end if math.isfinite(w_end) else max(duration, w_start)
        label = f"chunk_{idx:02d}_{format_mmss(w_start).replace(':', '')}-{format_mmss(end_for_label).replace(':', '')}"
        cached_parsed = chunks_dir / f"{label}.json"

        if cached_parsed.exists():
            parsed = json.loads(cached_parsed.read_text(encoding="utf-8"))
            sb, tr = validate_and_split(
                parsed=parsed,
                valid_frames=valid_frames,
                fallback_title=stem,
                video_name=video_name,
                excluded_files=excluded_files,
            )
            chunk_pairs.append((label, sb, tr))
            print(f"[{stem}] Reused cached {label} ({len(sb['moments'])} moments).")
            continue

        win_transcript, win_frames = slice_for_window(transcript, frames, w_start, w_end)
        if not win_transcript and not win_frames:
            print(f"[{stem}] Skipping empty {label}.")
            continue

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
            prompt = build_agent_prompt(
                base_instructions=base_instructions,
                video_name=video_name,
                frames_dir=frames_dir,
                excluded_files=excluded_files,
                transcript=win_transcript,
                frames=win_frames,
                window_info=win_info,
                repair_error=last_err,
            )
            print(f"[{stem}] {label} ({win_info['window_label']}) attempt {attempt + 1}/{max_retries + 1}...")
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
            except FileNotFoundError:
                raise
            except Exception as exc:
                last_err = str(exc)
                print(f"[{stem}] {label} attempt {attempt + 1} failed: {last_err}")

        if sb is None or tr is None or parsed is None:
            raise RuntimeError(f"[{stem}] Failed on {label}: {last_err}")

        cached_parsed.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
        chunk_pairs.append((label, sb, tr))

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
) -> None:
    stem = video_path.stem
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
        print(f"[{stem}] Reusing cached transcript & {len(frames)} frames.")
    else:
        print(f"[{stem}] Extracting audio & deduplicated frames (fps={sample_fps}, diff>={hash_threshold})...")
        extract_audio(video_path, wav_path)
        frames = extract_candidate_frames(video_path, frames_dir, sample_fps=sample_fps, hash_threshold=hash_threshold, max_width=max_width)
        print(f"[{stem}] Transcribing audio with faster-whisper ({whisper_model}, {device})...")
        transcript = transcribe_audio(wav_path, model_size=whisper_model, device=device)
        transcript_path.write_text(json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8")
        frames_json_path.write_text(json.dumps(frames, ensure_ascii=False, indent=2), encoding="utf-8")

    valid_frames = {f["file"] for f in frames}
    duration = estimate_duration(transcript, frames)
    use_chunks_initially = (chunk_mode == "on") or (chunk_mode == "auto" and duration >= chunk_threshold_sec)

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
            )
        except FileNotFoundError:
            raise
        except Exception as exc:
            if chunk_mode == "off":
                raise RuntimeError(f"[{stem}] Could not produce valid storyboard JSON: {exc}") from exc
            print(f"[{stem}] Single-shot failed ({exc}); falling back to time-window chunking...")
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
            )

    (v_dir / "storyboard.json").write_text(json.dumps(storyboard, ensure_ascii=False, indent=2), encoding="utf-8")
    (v_dir / "trajectory.json").write_text(json.dumps(trajectory, ensure_ascii=False, indent=2), encoding="utf-8")
    (v_dir / "trajectory.md").write_text(render_trajectory_md(storyboard["video_title"], trajectory), encoding="utf-8")

    out_html = output_root / f"{stem}.html"
    try:
        frames_rel_prefix = Path(os.path.relpath(frames_dir.resolve(), output_root.resolve())).as_posix()
    except ValueError:
        # Different drives on Windows: fall back to an absolute file URI.
        frames_rel_prefix = frames_dir.resolve().as_uri()
    out_html.write_text(render_storyboard_html(storyboard, frames_rel_prefix=frames_rel_prefix), encoding="utf-8")
    print(f"[{stem}] Done -> {out_html} ({len(storyboard['moments'])} moments)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Optimized hybrid storyboard generator (Python + OpenCode CLI).")
    parser.add_argument("--videos-dir", type=Path, default=Path("videos"))
    parser.add_argument("--excluded-dir", type=Path, default=Path("excluded"))
    parser.add_argument("--work-dir", type=Path, default=Path("work"))
    parser.add_argument("--output-dir", type=Path, default=Path("output"))
    parser.add_argument("--prompt-file", type=Path, default=Path("prompts/agent_final.md"))
    parser.add_argument("--whisper-model", default="base")
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    parser.add_argument("--sample-fps", type=float, default=1.0)
    parser.add_argument("--hash-threshold", type=int, default=5)
    parser.add_argument("--max-width", type=int, default=1280)
    parser.add_argument("--chunk-mode", default="auto", choices=["auto", "on", "off"])
    parser.add_argument("--chunk-threshold-seconds", type=float, default=900.0, help="Auto-chunk videos at or above this duration.")
    parser.add_argument("--chunk-seconds", type=float, default=600.0, help="Window length in seconds when chunking.")
    parser.add_argument("--chunk-overlap-seconds", type=float, default=20.0, help="Overlap in seconds between adjacent windows.")
    parser.add_argument("--model", default=None)
    parser.add_argument("--attach", "--server", dest="attach", default=None, help="Optional running OpenCode server URL (passed as --server).")
    parser.add_argument("--skip-prep", action="store_true", help="Reuse existing transcript.json and candidate_frames.json")
    args = parser.parse_args()

    if args.sample_fps <= 0:
        parser.error("--sample-fps must be greater than 0")
    if args.max_width <= 0:
        parser.error("--max-width must be greater than 0")
    if args.hash_threshold < 0:
        parser.error("--hash-threshold must be >= 0")
    if args.chunk_threshold_seconds <= 0:
        parser.error("--chunk-threshold-seconds must be greater than 0")
    if args.chunk_seconds <= 0:
        parser.error("--chunk-seconds must be greater than 0")
    if args.chunk_overlap_seconds < 0:
        parser.error("--chunk-overlap-seconds must be >= 0")
    if args.chunk_seconds <= args.chunk_overlap_seconds:
        parser.error("--chunk-seconds must be greater than --chunk-overlap-seconds")

    if not args.videos_dir.is_dir():
        print(f"Missing videos directory: {args.videos_dir}", file=sys.stderr)
        sys.exit(1)

    if not args.prompt_file.is_file():
        print(f"Missing prompt file: {args.prompt_file}", file=sys.stderr)
        sys.exit(1)

    videos = sorted(p for p in args.videos_dir.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS)

    if not videos:
        print(f"No videos found in {args.videos_dir}")
        return

    if not args.skip_prep and shutil.which("ffmpeg") is None:
        print("Could not find 'ffmpeg' on PATH. Install ffmpeg or use --skip-prep with cached inputs.", file=sys.stderr)
        sys.exit(1)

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
        )


if __name__ == "__main__":
    main()
