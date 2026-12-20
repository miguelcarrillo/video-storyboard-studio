import argparse
import json
from datetime import datetime
from pathlib import Path

STATUS_MAP = {
    "ok": "Correct",
    "c": "Correct",
    "partial": "Partial",
    "p": "Partial",
    "bad": "Incorrect",
    "i": "Incorrect",
    "dup": "Duplicate/Noisy",
    "d": "Duplicate/Noisy",
}

LEVER_MAP = {
    "c": "Context",
    "context": "Context",
    "w": "Workspace",
    "workspace": "Workspace",
    "i": "Instructions",
    "instructions": "Instructions",
    "n": "None",
    "none": "None",
}


def format_mmss(sec: float) -> str:
    total = max(0, int(round(sec)))
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def resolve_timestamp(m: dict) -> str:
    if m.get("timestamp"):
        return str(m["timestamp"])
    sec = m.get("seconds")
    if isinstance(sec, (int, float)):
        return format_mmss(float(sec))
    return "00:00"


def resolve_speech_text(m: dict) -> str:
    for key in ("speech_summary", "summary", "description", "transcript_excerpt"):
        val = m.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def prompt_choice(prompt_text: str, mapping: dict[str, str], default: str) -> str:
    while True:
        raw = input(f"{prompt_text} [{default}]: ").strip().lower()
        if not raw:
            return mapping[default]
        if raw in mapping:
            return mapping[raw]
        print(f"  Invalid choice. Valid options: {', '.join(sorted(set(mapping.keys())))}")


def load_existing_trajectory_preview(v_dir: Path) -> str:
    traj_json = v_dir / "trajectory.json"
    if traj_json.exists():
        try:
            traj = json.loads(traj_json.read_text(encoding="utf-8"))
            uncertainties = traj.get("uncertainties") or []
            decisions = traj.get("key_decisions") or []
            parts = []
            if decisions:
                parts.append(f"Logged {len(decisions)} key decision(s)")
            if uncertainties:
                parts.append(f"Logged {len(uncertainties)} uncertainty note(s): " + "; ".join(str(u) for u in uncertainties[:3]))
            if parts:
                return " | ".join(parts)
        except Exception:
            pass

    traj_md = v_dir / "trajectory.md"
    if traj_md.exists():
        txt = traj_md.read_text(encoding="utf-8", errors="replace").strip()
        lines = [ln.strip() for ln in txt.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        if lines:
            return " ".join(lines[:3])[:300]

    return "No trajectory.json or trajectory.md found in work folder."


def grade_storyboard(sb_path: Path, run_num: int) -> dict:
    v_dir = sb_path.parent
    data = json.loads(sb_path.read_text(encoding="utf-8"))
    moments = data.get("moments") if isinstance(data, dict) else []
    if not isinstance(moments, list):
        moments = []

    video_title = str((data.get("video_title") if isinstance(data, dict) else None) or v_dir.name)
    traj_preview = load_existing_trajectory_preview(v_dir)

    print(f"\n=== Grading: {video_title} (Run {run_num}) ===")
    print(f"Total extracted moments: {len(moments)}")
    print(f"Trajectory preview:    {traj_preview}")
    print("Status keys: ok (Correct) | partial (Partial) | bad (Incorrect) | dup (Duplicate/Noisy)")
    print("Lever keys:  c (Context) | w (Workspace)     | i (Instructions) | n (None)\n")

    graded_moments = []
    counts = {"Correct": 0, "Partial": 0, "Incorrect": 0, "Duplicate/Noisy": 0}

    for idx, m in enumerate(moments, start=1):
        if not isinstance(m, dict):
            continue
        ts = resolve_timestamp(m)
        cat = str(m.get("category") or "")
        title = str(m.get("title") or "Untitled Moment")
        speech = resolve_speech_text(m)
        frame_file = m.get("frame_file")
        rationale = str(m.get("selection_rationale") or "").strip()

        print(f"--- Moment #{idx}/{len(moments)} [{ts}] ({cat}) ---")
        print(f"Title:     {title}")
        print(f"Summary:   {speech}")
        raw_points = m.get("sub_points") or []
        sub_points = [str(point).strip() for point in raw_points if str(point).strip()] if isinstance(raw_points, list) else []
        for point in sub_points:
            print(f"  - {point}")
        print(f"Frame:     {frame_file or 'None'}")
        if rationale:
            print(f"Rationale: {rationale}")

        status = prompt_choice("  Grade (ok/partial/bad/dup)", STATUS_MAP, "ok")
        counts[status] += 1

        lever = "None"
        note = ""
        if status != "Correct":
            lever = prompt_choice("  Diagnosed lever (c/w/i/n)", LEVER_MAP, "i")
            note = input("  Short diagnostic note (optional): ").strip()

        graded_moments.append({
            "index": idx,
            "timestamp": ts,
            "category": cat,
            "title": title,
            "sub_points": sub_points,
            "frame_file": frame_file,
            "status": status,
            "lever": lever,
            "note": note,
        })
        print()

    print("--- Missed Moments & Trajectory Review ---")
    missed_raw = input("How many expected important moments were MISSED? [0]: ").strip()
    missed_count = int(missed_raw) if missed_raw.isdigit() else 0
    missed_notes = []
    for i in range(missed_count):
        desc = input(f"  Missed #{i + 1} description + lever (e.g. '01:20 REST vs GraphQL comparison [Instructions]'): ").strip()
        if desc:
            missed_notes.append(desc)

    trajectory_obs = input("Trajectory observation (what did the agent log/miss in its decision trail?): ").strip()
    lever_changes = input("Lever changes applied BEFORE this run (or 'Baseline' for Run 1): ").strip() or "Baseline"

    total_errors = counts["Incorrect"] + counts["Duplicate/Noisy"] + missed_count
    return {
        "run": run_num,
        "timestamp_graded": datetime.now().isoformat(timespec="seconds"),
        "video_stem": v_dir.name,
        "video_title": video_title,
        "lever_changes_applied": lever_changes,
        "counts": counts,
        "missed_count": missed_count,
        "missed_notes": missed_notes,
        "total_extracted": len(graded_moments),
        "total_errors_plus_missed": total_errors,
        "trajectory_preview": traj_preview,
        "trajectory_observation": trajectory_obs,
        "moments": graded_moments,
    }


def render_markdown_report(current: dict, previous: dict | None) -> str:
    c = current["counts"]
    lines = [
        f"# Evaluation Report — {current['video_title']} (Run {current['run']})",
        "",
        f"- **Graded at:** {current['timestamp_graded']}",
        f"- **Lever changes applied:** {current['lever_changes_applied']}",
        f"- **Extracted moments:** {current['total_extracted']}",
        f"- **Breakdown:** Correct = `{c['Correct']}` | Partial = `{c['Partial']}` | Incorrect = `{c['Incorrect']}` | Duplicate/Noisy = `{c['Duplicate/Noisy']}` | Missed = `{current['missed_count']}`",
        f"- **Total Issues (Incorrect + Duplicate + Missed):** `{current['total_errors_plus_missed']}`",
        "",
    ]

    if previous:
        pc = previous["counts"]
        delta_issues = current["total_errors_plus_missed"] - previous["total_errors_plus_missed"]
        sign = "+" if delta_issues > 0 else ""
        lines.extend([
            f"## Comparison: Run {current['run']} vs. Run {previous['run']}",
            "",
            f"- **Prior lever changes:** {previous.get('lever_changes_applied', 'Baseline')}",
            f"- **Current lever changes:** {current['lever_changes_applied']}",
            "",
            "| Metric | Run " + str(previous["run"]) + " | Run " + str(current["run"]) + " | Delta |",
            "| :--- | :---: | :---: | :---: |",
            f"| Correct | {pc['Correct']} | {c['Correct']} | {c['Correct'] - pc['Correct']:+d} |",
            f"| Partial | {pc['Partial']} | {c['Partial']} | {c['Partial'] - pc['Partial']:+d} |",
            f"| Incorrect | {pc['Incorrect']} | {c['Incorrect']} | {c['Incorrect'] - pc['Incorrect']:+d} |",
            f"| Duplicate/Noisy | {pc['Duplicate/Noisy']} | {c['Duplicate/Noisy']} | {c['Duplicate/Noisy'] - pc['Duplicate/Noisy']:+d} |",
            f"| Missed | {previous['missed_count']} | {current['missed_count']} | {current['missed_count'] - previous['missed_count']:+d} |",
            f"| **Total Issues** | **{previous['total_errors_plus_missed']}** | **{current['total_errors_plus_missed']}** | **{sign}{delta_issues}** |",
            "",
        ])

    lines.extend([
        "## Trajectory Review",
        f"- **Artifact preview:** {current.get('trajectory_preview', '')}",
        f"- **Reviewer observation:** {current['trajectory_observation'] or '_No trajectory notes recorded._'}",
        "",
    ])

    if current["missed_notes"]:
        lines.append("## Missed Important Moments")
        for note in current["missed_notes"]:
            lines.append(f"- {note}")
        lines.append("")

    lines.extend([
        "## Per-Moment Audit",
        "",
        "| # | Timestamp | Category | Title | Status | Lever | Note |",
        "| :---: | :---: | :--- | :--- | :--- | :--- | :--- |",
    ])
    for m in current["moments"]:
        title = m["title"].replace("|", "\\|")
        note = m["note"].replace("|", "\\|")
        lines.append(
            f"| {m['index']} | `{m['timestamp']}` | {m['category']} | {title} | **{m['status']}** | {m['lever']} | {note} |"
        )

    return "\n".join(lines) + "\n"


def resolve_video_dir(work_dir: Path, video_stem: str | None) -> Path:
    if video_stem:
        v_dir = work_dir / video_stem
        if (v_dir / "storyboard.json").exists():
            return v_dir
        # Case-insensitive / partial fallback match
        matches = [
            d for d in work_dir.iterdir()
            if d.is_dir() and video_stem.lower() in d.name.lower() and (d / "storyboard.json").exists()
        ]
        if len(matches) == 1:
            return matches[0]
        raise FileNotFoundError(f"Could not find storyboard.json for '{video_stem}' in {work_dir}")

    available = sorted(d for d in work_dir.iterdir() if d.is_dir() and (d / "storyboard.json").exists())
    if not available:
        raise FileNotFoundError(f"No folders containing storyboard.json found in {work_dir}")
    if len(available) == 1:
        return available[0]

    print("Available storyboards to grade:")
    for idx, d in enumerate(available, start=1):
        print(f"  {idx}. {d.name}")
    while True:
        choice = input("Select number [1]: ").strip()
        if not choice:
            return available[0]
        if choice.isdigit() and 1 <= int(choice) <= len(available):
            return available[int(choice) - 1]


def main() -> None:
    parser = argparse.ArgumentParser(description="Interactive terminal grader for storyboard.json runs.")
    parser.add_argument("--work-dir", type=Path, default=Path("work"))
    parser.add_argument("--video-stem", default=None, required=False, help="Folder name inside --work-dir (e.g. graphql_100s)")
    parser.add_argument("--run", type=int, required=True, help="Run number (1, 2, 3...)")
    args = parser.parse_args()

    v_dir = resolve_video_dir(args.work_dir, args.video_stem)
    sb_path = v_dir / "storyboard.json"
    if not sb_path.exists():
        raise FileNotFoundError(f"Could not find {sb_path}")

    result = grade_storyboard(sb_path, args.run)

    prev_data = None
    if args.run > 1:
        prev_json = v_dir / f"eval_run_{args.run - 1}.json"
        if prev_json.exists():
            prev_data = json.loads(prev_json.read_text(encoding="utf-8"))

    out_json = v_dir / f"eval_run_{args.run}.json"
    out_md = v_dir / f"eval_run_{args.run}.md"

    out_json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    out_md.write_text(render_markdown_report(result, prev_data), encoding="utf-8")

    print(f"Saved JSON audit:     {out_json}")
    print(f"Saved Markdown audit: {out_md}")


if __name__ == "__main__":
    main()
