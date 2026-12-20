"""Shared OpenCode CLI invocation and tolerant JSON extraction."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any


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
