#!/usr/bin/env python3
"""Cross-platform subprocess runner using argument lists (never shell=True)."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def run_command(
    args: Sequence[str | Path],
    *,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = 120.0,
    metrics: Any = None,
    stage: str | None = None,
) -> dict[str, Any]:
    """Execute a command safely with explicit cwd, timeout, and structured result.

    Always invokes ``subprocess.run(..., shell=False)`` with an argument list.
    Captures stdout, stderr, returncode, duration, and timeout/OS errors.
    """
    if isinstance(args, (str, bytes)):
        raise TypeError("run_command expects a sequence of arguments, not a shell string.")
    cmd = [str(part) for part in args]
    if not cmd:
        raise ValueError("run_command requires a non-empty argument sequence.")

    work_dir = Path(cwd).resolve() if cwd is not None else PROJECT_ROOT
    start = time.perf_counter()
    result: dict[str, Any] = {
        "cmd": cmd,
        "cwd": str(work_dir),
        "returncode": None,
        "stdout": "",
        "stderr": "",
        "duration_s": 0.0,
        "timed_out": False,
        "ok": False,
        "error": None,
    }
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(work_dir),
            env=dict(env) if env is not None else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
        )
        result["returncode"] = int(proc.returncode)
        result["stdout"] = proc.stdout or ""
        result["stderr"] = proc.stderr or ""
        result["ok"] = proc.returncode == 0
    except subprocess.TimeoutExpired as exc:
        result["timed_out"] = True
        result["stdout"] = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        result["stderr"] = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        result["error"] = f"Command timed out after {timeout}s"
    except OSError as exc:
        result["error"] = str(exc)
    finally:
        elapsed = round(time.perf_counter() - start, 6)
        result["duration_s"] = elapsed
        if metrics is not None:
            metrics.record_command(result["returncode"])
            if stage:
                metrics.add_duration(stage, elapsed)
    return result
