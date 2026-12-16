import argparse
import os
import sys
import shutil
import subprocess
from pathlib import Path


def invoke_opencode(prompt: str, run_dir: Path, workdir: Path, model: str | None, attach: str | None) -> str:
    exe = shutil.which("opencode")
    if not exe:
        raise FileNotFoundError("Could not find 'opencode' on PATH.")

    run_dir.mkdir(parents=True, exist_ok=True)
    prompt_file = run_dir / "prompt_run.md"
    prompt_file.write_text(prompt, encoding="utf-8")

    short_instruction = f"Read and follow all instructions in {prompt_file.resolve()}"
    args = ["run", "--format", "default"]
    if model:
        args.extend(["--model", model])
    if attach:
        args.extend(["--attach", attach])
    args.append(short_instruction)

    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        cmd = ["cmd.exe", "/d", "/s", "/c", exe, *args]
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


def main() -> None:
    parser = argparse.ArgumentParser(description="Direct OpenCode CLI to build storyboard and trajectory artifacts.")
    parser.add_argument("--work-dir", type=Path, default=Path("work"))
    parser.add_argument("--output-dir", type=Path, default=Path("output"))
    parser.add_argument("--prompt-file", type=Path, default=Path("prompts/agent_v1.md"))
    parser.add_argument("--video-stem", default=None, help="Optional single video folder inside --work-dir")
    parser.add_argument("--model", default=None, help="Provider/model passed to opencode run")
    parser.add_argument("--attach", default=None, help="Optional running opencode serve URL")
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
