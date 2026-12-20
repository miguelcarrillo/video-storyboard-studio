import argparse
import sys
from pathlib import Path

from build_storyboard import invoke_opencode as _invoke_opencode


def invoke_opencode(prompt: str, run_dir: Path, workdir: Path, model: str | None, attach: str | None) -> str:
    """Delegate to the shared OpenCode invocation (Windows-safe quoting + --server)."""
    return _invoke_opencode(prompt, run_dir=run_dir, workdir=workdir, model=model, attach=attach)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Legacy direct OpenCode agent runner (writes files itself via the agent). "
        "Use build_storyboard.py for the validated pipeline."
    )
    parser.add_argument("--work-dir", type=Path, default=Path("work"))
    parser.add_argument("--output-dir", type=Path, default=Path("output"))
    parser.add_argument("--prompt-file", type=Path, default=Path("prompts/agent_v1.md"))
    parser.add_argument("--video-stem", default=None, help="Optional single video folder inside --work-dir")
    parser.add_argument("--model", default=None, help="Provider/model passed to opencode run")
    parser.add_argument("--attach", "--server", dest="attach", default=None, help="Optional running opencode serve URL (passed as --server).")
    args = parser.parse_args()

    if not args.prompt_file.exists():
        print(f"Missing prompt file: {args.prompt_file}", file=sys.stderr)
        sys.exit(1)

    base_prompt = args.prompt_file.read_text(encoding="utf-8")
    args.output_dir.mkdir(parents=True, exist_ok=True)

    targets = (
        [args.work_dir / args.video_stem]
        if args.video_stem
        else [p for p in sorted(args.work_dir.iterdir()) if p.is_dir() and (p / "transcript.json").exists()]
    )

    if not targets:
        print("No prepared video folders found in work/. Run prep_inputs.py first.")
        return

    for v_dir in targets:
        stem = v_dir.name
        out_html = args.output_dir / f"{stem}.html"
        task_prompt = (
            f"{base_prompt}\n\n"
            f"TARGET WORKSPACE:\n"
            f"- Video stem: {stem}\n"
            f"- Transcript file: {v_dir / 'transcript.json'}\n"
            f"- Candidate frames JSON: {v_dir / 'candidate_frames.json'}\n"
            f"- Candidate frames directory: {v_dir / 'frames'}\n"
            f"- Output storyboard JSON: {v_dir / 'storyboard.json'}\n"
            f"- Output trajectory JSON: {v_dir / 'trajectory.json'}\n"
            f"- Output trajectory Markdown: {v_dir / 'trajectory.md'}\n"
            f"- Output HTML storyboard: {out_html}\n"
        )
        print(f"[{stem}] Handing task to OpenCode...")
        output = invoke_opencode(
            task_prompt,
            run_dir=v_dir,
            workdir=Path.cwd(),
            model=args.model,
            attach=args.attach,
        )
        (v_dir / "agent_last_run.log").write_text(output, encoding="utf-8")
        print(f"[{stem}] Completed. Log saved to {v_dir / 'agent_last_run.log'}")


if __name__ == "__main__":
    main()
