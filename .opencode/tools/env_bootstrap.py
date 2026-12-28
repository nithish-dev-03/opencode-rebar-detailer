#!/usr/bin/env python3
"""Centralized cross-platform environment bootstrap and readiness validator.

Stdlib-only so it can run even before project dependencies are installed.
Enforces project virtual environment priority without silently falling back
to unrelated global Python installations:
  - Windows: .venv\\Scripts\\python.exe
  - Linux/POSIX: .venv/bin/python

Docker / container images may explicitly opt in to the container's interpreter
by setting REBAR_ALLOW_SYSTEM_PYTHON=1.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import platform
import re
import shutil
import sys
from pathlib import Path, PureWindowsPath
from typing import Any, Mapping

HERE = Path(__file__).resolve().parent
DEFAULT_PROJECT_ROOT = HERE.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from convert_dwg import check_converter_readiness  # noqa: E402
from errors import (  # noqa: E402
    DEPENDENCY_MISSING,
    ENVIRONMENT_NOT_READY,
    PYTHON_NOT_FOUND,
    exit_code_for,
)
from subprocess_runner import run_command  # noqa: E402
from telemetry import RunMetrics  # noqa: E402

MIN_PYTHON_VERSION = (3, 10)
RECOMMENDED_PYTHON_VERSION = (3, 12)
ALLOW_SYSTEM_ENV = "REBAR_ALLOW_SYSTEM_PYTHON"

_FALLBACK_REQUIREMENTS = [
    ("ezdxf", "1.3.0"),
    ("pypdf", "4.0.0"),
]


def _is_windows(platform_name: str | None = None) -> bool:
    if platform_name is not None:
        return "win" in platform_name.lower()
    return os.name == "nt" or sys.platform.startswith("win")


def detect_shell(env: Mapping[str, str] | None = None, is_win: bool | None = None) -> dict[str, str]:
    """Best-effort detection of the active shell without spawning subprocesses."""
    env_map = os.environ if env is None else env
    win = _is_windows(None if is_win is None else ("windows" if is_win else "linux"))

    shell_env = (env_map.get("SHELL") or "").strip()
    if shell_env:
        name = Path(shell_env).name.lower()
        return {"name": name, "source": "SHELL"}
    if env_map.get("PSModulePath"):
        if win and not env_map.get("PROMPT"):
            return {"name": "powershell", "source": "PSModulePath"}
        if env_map.get("POWERSHELL_DISTRIBUTION_CHANNEL"):
            return {"name": "pwsh", "source": "POWERSHELL_DISTRIBUTION_CHANNEL"}
    comspec = (env_map.get("COMSPEC") or env_map.get("ComSpec") or "").strip()
    if win and comspec:
        if env_map.get("PSModulePath"):
            return {"name": "powershell", "source": "PSModulePath+ComSpec"}
        return {"name": PureWindowsPath(comspec).stem.lower(), "source": "ComSpec"}
    return {"name": "unknown", "source": "none"}


def resolve_project_root(project_root: str | Path | None = None) -> Path:
    if project_root is not None:
        return Path(project_root).expanduser().resolve()
    return DEFAULT_PROJECT_ROOT


def validate_project_root(root: Path) -> tuple[bool, list[str]]:
    """Verify the project root directory contains the expected repository markers."""
    missing = []
    if not root.is_dir():
        return False, [f"Project root directory does not exist: {root}"]
    if not (root / "config.md").is_file():
        missing.append("config.md")
    if not (root / ".opencode" / "tools").is_dir():
        missing.append(".opencode/tools")
    return len(missing) == 0, missing


def venv_python_path(project_root: Path, is_win: bool | None = None) -> Path:
    """Expected project virtual environment Python executable for the OS."""
    win = _is_windows(None if is_win is None else ("windows" if is_win else "linux"))
    if win:
        return project_root / ".venv" / "Scripts" / "python.exe"
    return project_root / ".venv" / "bin" / "python"


def setup_command_for(
    project_root: Path,
    *,
    is_win: bool | None = None,
    missing_deps: bool = False,
) -> str:
    """Return a single actionable setup command for the detected OS."""
    win = _is_windows(None if is_win is None else ("windows" if is_win else "linux"))
    if win:
        if missing_deps:
            return r".venv\Scripts\python.exe -m pip install -r requirements.txt"
        return r"py -3.12 -m venv .venv; .venv\Scripts\python.exe -m pip install -r requirements.txt"
    if missing_deps:
        return ".venv/bin/python -m pip install -r requirements.txt"
    return "python3.12 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt"


def parse_requirements(requirements_path: Path) -> list[tuple[str, str | None]]:
    """Parse package names and optional >= minimum versions from requirements.txt."""
    if not requirements_path.is_file():
        return list(_FALLBACK_REQUIREMENTS)
    items: list[tuple[str, str | None]] = []
    for raw in requirements_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        m = re.match(r"^([A-Za-z0-9_.\-]+)\s*(?:>=\s*([0-9][0-9A-Za-z.\-]*))?", line)
        if m:
            items.append((m.group(1), m.group(2)))
    return items or list(_FALLBACK_REQUIREMENTS)


def _version_tuple(ver_str: str) -> tuple[int, ...]:
    nums = [int(p) for p in re.findall(r"\d+", ver_str or "")]
    return tuple(nums[:3]) if nums else (0,)


def _check_python_and_deps_local(
    requirements: list[tuple[str, str | None]],
) -> dict[str, Any]:
    ver = tuple(sys.version_info[:3])
    installed: dict[str, str] = {}
    missing: list[dict[str, Any]] = []
    for pkg, min_ver in requirements:
        try:
            found = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            missing.append({"package": pkg, "required": f">={min_ver}" if min_ver else "any", "installed": None})
            continue
        installed[pkg] = found
        if min_ver and _version_tuple(found) < _version_tuple(min_ver):
            missing.append({"package": pkg, "required": f">={min_ver}", "installed": found})
    return {
        "version": f"{ver[0]}.{ver[1]}.{ver[2]}",
        "version_tuple": list(ver),
        "installed": installed,
        "missing": missing,
    }


def _check_python_and_deps_subprocess(
    python_exe: str,
    requirements: list[tuple[str, str | None]],
    cwd: Path,
    metrics: RunMetrics,
) -> dict[str, Any]:
    probe_code = (
        "import importlib.metadata, json, re, sys\n"
        f"reqs = {requirements!r}\n"
        "def vt(s):\n"
        "    n = [int(x) for x in re.findall(r'\\d+', s or '')]\n"
        "    return tuple(n[:3]) if n else (0,)\n"
        "installed, missing = {}, []\n"
        "for pkg, mv in reqs:\n"
        "    try:\n"
        "        f = importlib.metadata.version(pkg)\n"
        "    except importlib.metadata.PackageNotFoundError:\n"
        "        missing.append({'package': pkg, 'required': f'>={mv}' if mv else 'any', 'installed': None})\n"
        "        continue\n"
        "    installed[pkg] = f\n"
        "    if mv and vt(f) < vt(mv):\n"
        "        missing.append({'package': pkg, 'required': f'>={mv}', 'installed': f})\n"
        "print(json.dumps({'version': f'{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}',"
        " 'version_tuple': list(sys.version_info[:3]), 'installed': installed, 'missing': missing}))\n"
    )
    res = run_command(
        [python_exe, "-c", probe_code],
        cwd=cwd,
        timeout=30.0,
        metrics=metrics,
    )
    if not res["ok"]:
        raise RuntimeError(res.get("error") or res.get("stderr") or f"Exit code {res.get('returncode')}")
    return json.loads(res["stdout"].strip())


def _same_executable(a: str | Path, b: str | Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return str(a) == str(b)


def inspect_environment(
    *,
    project_root: str | Path | None = None,
    allow_system_python: bool | None = None,
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
    metrics: RunMetrics | None = None,
) -> dict[str, Any]:
    """Build a complete structured environment readiness report."""
    env_map = os.environ if env is None else env
    run_metrics = metrics or RunMetrics()
    is_win = _is_windows(platform_name)
    if allow_system_python is None:
        allow_system = str(env_map.get(ALLOW_SYSTEM_ENV, "")).strip().lower() in {"1", "true", "yes"}
    else:
        allow_system = bool(allow_system_python)

    root = resolve_project_root(project_root)
    plat_info = {
        "system": "Windows" if (platform_name and is_win) else (platform_name or platform.system()),
        "release": platform.release(),
        "machine": platform.machine(),
        "python_platform": "win32" if (platform_name and is_win) else sys.platform,
    }
    shell_info = detect_shell(env=env_map, is_win=is_win)

    with run_metrics.measure("environment_bootstrap_s"):
        root_ok, root_missing = validate_project_root(root)
        expected_venv_py = venv_python_path(root, is_win=is_win)
        interpreter_exe: str | None = None
        interpreter_source: str | None = None

        if expected_venv_py.is_file():
            interpreter_exe = str(expected_venv_py)
            interpreter_source = "project_venv"
        elif allow_system and sys.executable and Path(sys.executable).is_file():
            interpreter_exe = str(Path(sys.executable).resolve())
            interpreter_source = "system_explicit"

        converter_status = check_converter_readiness(env=env_map, is_win=is_win)
        tools_info = {
            "pdftotext": shutil.which("pdftotext"),
            "pdfinfo": shutil.which("pdfinfo"),
            "oda_file_converter": converter_status.get("oda_file_converter"),
            "xvfb": converter_status.get("xvfb"),
            "xvfb_required": converter_status.get("xvfb_required"),
            "dwg_conversion_ready": bool(converter_status.get("ok")),
        }

    def _finish(
        *,
        ok: bool,
        error_code: str | None,
        message: str,
        python_info: dict[str, Any],
        deps_info: dict[str, Any],
        setup_cmd: str | None = None,
    ) -> dict[str, Any]:
        return {
            "ok": ok,
            "status": "ready" if ok else (error_code or ENVIRONMENT_NOT_READY).lower(),
            "error_code": error_code,
            "retryable": False if not ok else None,
            "message": message,
            "platform": plat_info,
            "shell": shell_info,
            "project_root": str(root),
            "working_dir_valid": root_ok,
            "working_dir_missing": root_missing,
            "expected_venv_python": str(expected_venv_py),
            "python": python_info,
            "dependencies": deps_info,
            "tools": tools_info,
            "setup_command": setup_cmd,
            "timings": run_metrics.timings_dict(),
            "counters": run_metrics.counters_dict(),
        }

    if not root_ok:
        return _finish(
            ok=False,
            error_code=ENVIRONMENT_NOT_READY,
            message=f"Invalid project root '{root}'. Missing markers: {', '.join(root_missing)}.",
            python_info={"executable": None, "source": None, "version": None, "version_ok": False,
                         "recommended_version": "3.12", "is_recommended": False, "matches_current": False},
            deps_info={"required": [], "installed": {}, "missing": [], "ok": False},
            setup_cmd=None,
        )

    if not interpreter_exe:
        cmd = setup_command_for(root, is_win=is_win, missing_deps=False)
        return _finish(
            ok=False,
            error_code=PYTHON_NOT_FOUND,
            message=(
                f"Project virtual environment Python not found at '{expected_venv_py}'. "
                "Refusing to silently fall back to a global Python installation."
            ),
            python_info={"executable": None, "source": None, "version": None, "version_ok": False,
                         "recommended_version": "3.12", "is_recommended": False, "matches_current": False},
            deps_info={"required": [], "installed": {}, "missing": [], "ok": False},
            setup_cmd=cmd,
        )

    requirements = parse_requirements(root / "requirements.txt")
    matches_current = _same_executable(interpreter_exe, sys.executable)

    with run_metrics.measure("dependency_validation_s"):
        try:
            if matches_current:
                probe = _check_python_and_deps_local(requirements)
            else:
                probe = _check_python_and_deps_subprocess(interpreter_exe, requirements, root, run_metrics)
        except Exception as exc:
            cmd = setup_command_for(root, is_win=is_win, missing_deps=False)
            return _finish(
                ok=False,
                error_code=ENVIRONMENT_NOT_READY,
                message=f"Project Python interpreter '{interpreter_exe}' failed to execute: {exc}",
                python_info={"executable": interpreter_exe, "source": interpreter_source, "version": None,
                             "version_ok": False, "recommended_version": "3.12", "is_recommended": False,
                             "matches_current": matches_current},
                deps_info={"required": [p for p, _ in requirements], "installed": {}, "missing": [], "ok": False},
                setup_cmd=cmd,
            )

    ver_tuple = tuple(probe.get("version_tuple") or (0, 0, 0))
    version_ok = ver_tuple[:2] >= MIN_PYTHON_VERSION
    is_recommended = ver_tuple[:2] == RECOMMENDED_PYTHON_VERSION
    python_info = {
        "executable": interpreter_exe,
        "source": interpreter_source,
        "version": probe.get("version"),
        "version_ok": version_ok,
        "min_version": f"{MIN_PYTHON_VERSION[0]}.{MIN_PYTHON_VERSION[1]}",
        "recommended_version": f"{RECOMMENDED_PYTHON_VERSION[0]}.{RECOMMENDED_PYTHON_VERSION[1]}",
        "is_recommended": is_recommended,
        "matches_current": matches_current,
    }
    missing = list(probe.get("missing") or [])
    deps_info = {
        "required": [p for p, _ in requirements],
        "installed": dict(probe.get("installed") or {}),
        "missing": missing,
        "ok": len(missing) == 0,
    }

    if not version_ok:
        cmd = setup_command_for(root, is_win=is_win, missing_deps=False)
        return _finish(
            ok=False,
            error_code=ENVIRONMENT_NOT_READY,
            message=(
                f"Unsupported Python version {probe.get('version')} at '{interpreter_exe}'. "
                f"Requires Python {MIN_PYTHON_VERSION[0]}.{MIN_PYTHON_VERSION[1]}+ "
                f"(recommended: {RECOMMENDED_PYTHON_VERSION[0]}.{RECOMMENDED_PYTHON_VERSION[1]})."
            ),
            python_info=python_info,
            deps_info=deps_info,
            setup_cmd=cmd,
        )

    if missing:
        cmd = setup_command_for(root, is_win=is_win, missing_deps=True)
        missing_names = ", ".join(m["package"] for m in missing)
        return _finish(
            ok=False,
            error_code=DEPENDENCY_MISSING,
            message=(
                f"Required Python dependencies are missing or outdated in '{interpreter_exe}': {missing_names}."
            ),
            python_info=python_info,
            deps_info=deps_info,
            setup_cmd=cmd,
        )

    return _finish(
        ok=True,
        error_code=None,
        message="Environment is ready.",
        python_info=python_info,
        deps_info=deps_info,
        setup_cmd=None,
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project-root", default=None, help="Explicit project root directory")
    ap.add_argument(
        "--allow-system-python",
        action="store_true",
        default=None,
        help="Explicitly allow current system Python if .venv is absent (for containers/CI only).",
    )
    args = ap.parse_args()
    report = inspect_environment(
        project_root=args.project_root,
        allow_system_python=args.allow_system_python,
    )
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["ok"] else exit_code_for(report["error_code"]))


if __name__ == "__main__":
    main()
