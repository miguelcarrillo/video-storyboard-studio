"""Shared OpenCode CLI invocation and tolerant JSON extraction."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from pipeline.errors import (
    OpenCodeError,
    OpenCodeTimeoutError,
    PipelineCancelled,
    ValidationRepairError,
)

DEFAULT_OPENCODE_TIMEOUT_SEC = 600.0
POLL_INTERVAL_SEC = 0.1


def _terminate_process(proc: subprocess.Popen[str]) -> None:
    """Kill the agent process and any children it spawned (Windows or POSIX)."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                text=True,
                timeout=10,
            )
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except (subprocess.TimeoutExpired, OSError):
        pass


def invoke_opencode(
    prompt_text: str,
    run_dir: Path,
    workdir: Path,
    model: str | None,
    attach: str | None,
    *,
    timeout: float | None = None,
    cancel_event: threading.Event | None = None,
    prompt_name: str | None = None,
) -> str:
    exe = shutil.which("opencode")
    if not exe:
        raise FileNotFoundError("Could not find 'opencode' on PATH.")

    run_dir.mkdir(parents=True, exist_ok=True)
    # Each invocation must own its prompt file: parallel workers (for example
    # chunk windows or bundle items) may share a run directory, and OpenCode reads
    # the file asynchronously via the path embedded in the instruction.
    file_name = prompt_name or f"prompt_{uuid.uuid4().hex[:12]}.md"
    prompt_file = run_dir / Path(file_name).name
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

    limit = DEFAULT_OPENCODE_TIMEOUT_SEC if timeout is None else float(timeout)
    if limit <= 0:
        limit = DEFAULT_OPENCODE_TIMEOUT_SEC

    # Temporary files avoid pipe-buffer deadlocks while polling for cancel/timeout.
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as out_fh, \
            tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as err_fh:
        popen_kwargs: dict[str, Any] = {}
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(
            cmd,
            cwd=str(workdir),
            stdout=out_fh,
            stderr=err_fh,
            text=True,
            encoding="utf-8",
            errors="replace",
            **popen_kwargs,
        )
        started = time.monotonic()
        cancelled = False
        timed_out = False
        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    _terminate_process(proc)
                    break
                if time.monotonic() - started > limit:
                    timed_out = True
                    _terminate_process(proc)
                    break
                time.sleep(POLL_INTERVAL_SEC)
        except BaseException:
            _terminate_process(proc)
            raise

        if cancelled:
            raise PipelineCancelled("Pipeline cancelled during OpenCode invocation.")
        if timed_out:
            raise OpenCodeTimeoutError(
                f"opencode run timed out after {limit:.1f}s and was terminated."
            )
        returncode = proc.wait()
        out_fh.seek(0)
        err_fh.seek(0)
        stdout = out_fh.read()
        stderr = err_fh.read()

    if returncode != 0:
        raise OpenCodeError(f"opencode run failed (exit {returncode}):\n{stderr or stdout}")
    return stdout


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
        raise ValidationRepairError("Expected a JSON object at the top level.")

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
        raise ValidationRepairError(str(last_error)) from last_error
    raise ValidationRepairError("No JSON object found in response.")


__all__ = [
    "DEFAULT_OPENCODE_TIMEOUT_SEC",
    "extract_json_object",
    "invoke_opencode",
]
