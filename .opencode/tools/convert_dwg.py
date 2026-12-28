#!/usr/bin/env python3
"""DWG <-> DXF conversion using ODA File Converter (cross-platform).

Discovery order for ODA File Converter:
  1. ODA_FILE_CONVERTER environment variable
  2. PATH (ODAFileConverter, ODAFileConverterApp, ODAFileConverter.exe)
  3. Windows standard install directories under Program Files / LocalAppData
     (when running on Windows)
  4. Linux/POSIX standard directories (~/.local/opt/oda-file-converter,
     /opt/oda-file-converter, /usr/bin, /usr/local/bin)

On Linux/POSIX headless environments, a private Xvfb virtual display is started
automatically (XVFB_BIN env var, PATH, ~/.local/opt/xvfb, /usr/bin). On Windows,
ODA File Converter runs directly without Xvfb.

Usage:
    python .opencode/tools/convert_dwg.py <input.dwg> --output <output.dxf>
    python .opencode/tools/convert_dwg.py <input.dxf> --output <output.dwg> --to-dwg
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Mapping

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from errors import (  # noqa: E402
    CONVERSION_FAILED,
    CONVERTER_NOT_FOUND,
    INVALID_DWG_DXF,
    PipelineError,
    exit_code_for,
)
from subprocess_runner import run_command  # noqa: E402

VERSION_MAP = {
    b"AC1015": "ACAD2000",
    b"AC1018": "ACAD2004",
    b"AC1021": "ACAD2007",
    b"AC1024": "ACAD2010",
    b"AC1027": "ACAD2013",
    b"AC1032": "ACAD2018",
}

_DWG_HEADER_RE = re.compile(rb"^AC10\d{2}$")
_BINARY_DXF_MAGIC = b"AutoCAD Binary DXF"
_WINDOWS_EXEC_EXTS = {".exe", ".bat", ".cmd", ".com"}


def _is_windows(is_win: bool | None = None) -> bool:
    if is_win is not None:
        return bool(is_win)
    return os.name == "nt" or sys.platform.startswith("win")


def _is_executable(path: Path, is_win: bool) -> bool:
    if not path.is_file():
        return False
    if is_win:
        # On Windows, check file extension or fall back to os.access.
        if path.suffix.lower() in _WINDOWS_EXEC_EXTS:
            return True
        return os.access(path, os.X_OK)
    return os.access(path, os.X_OK)


def _first_existing(candidates, is_win: bool = False) -> str | None:
    for c in candidates:
        if not c:
            continue
        try:
            p = Path(c).expanduser()
        except (OSError, ValueError):
            continue
        if _is_executable(p, is_win):
            return str(p)
    return None


def _windows_oda_candidates(env: Mapping[str, str]) -> list[Path]:
    """Collect standard Windows ODA File Converter install locations (newest first)."""
    roots = [
        env.get("PROGRAMFILES") or env.get("ProgramFiles"),
        env.get("PROGRAMFILES(X86)") or env.get("ProgramFiles(x86)"),
        env.get("LOCALAPPDATA"),
    ]
    found: list[Path] = []
    for root in roots:
        if not root:
            continue
        base = Path(root)
        for oda_parent in (base / "ODA", base / "Programs" / "ODA"):
            try:
                if oda_parent.is_dir():
                    matches = sorted(
                        oda_parent.glob("ODAFileConverter*/ODAFileConverter.exe"),
                        reverse=True,
                    )
                    found.extend(matches)
                    direct = oda_parent / "ODAFileConverter.exe"
                    if direct.is_file():
                        found.append(direct)
            except OSError:
                continue
    return found


def find_oda(env: Mapping[str, str] | None = None, is_win: bool | None = None) -> str | None:
    """Locate the ODA File Converter executable on Windows or Linux/POSIX."""
    env_map = os.environ if env is None else env
    win = _is_windows(is_win)
    candidates: list[str | Path | None] = [
        env_map.get("ODA_FILE_CONVERTER"),
        shutil.which("ODAFileConverter"),
        shutil.which("ODAFileConverterApp"),
    ]
    if win:
        candidates.append(shutil.which("ODAFileConverter.exe"))
        candidates.extend(_windows_oda_candidates(env_map))
    else:
        candidates.extend([
            Path.home() / ".local" / "opt" / "oda-file-converter" / "ODAFileConverter",
            Path("/opt/oda-file-converter/ODAFileConverter"),
            Path("/usr/bin/ODAFileConverter"),
            Path("/usr/local/bin/ODAFileConverter"),
        ])
    return _first_existing(candidates, is_win=win)


def find_xvfb(env: Mapping[str, str] | None = None, is_win: bool | None = None) -> str | None:
    """Locate Xvfb on Linux/POSIX. Always returns None on Windows (not required)."""
    win = _is_windows(is_win)
    if win:
        return None
    env_map = os.environ if env is None else env
    return _first_existing([
        env_map.get("XVFB_BIN"),
        shutil.which("Xvfb"),
        Path.home() / ".local" / "opt" / "xvfb" / "Xvfb",
        Path("/usr/bin/Xvfb"),
        Path("/usr/local/bin/Xvfb"),
    ], is_win=False)


def _oda_install_hint(is_win: bool) -> str:
    if is_win:
        return (
            "Install ODA File Converter for Windows from https://www.opendesign.com/guestfiles/oda_file_converter "
            "(default path under C:\\Program Files\\ODA\\ODAFileConverter ...\\ODAFileConverter.exe) "
            "or set the ODA_FILE_CONVERTER environment variable to its full executable path."
        )
    return (
        "Install ODA File Converter (e.g. under ~/.local/opt/oda-file-converter/ODAFileConverter "
        "or /opt/oda-file-converter/ODAFileConverter) and Xvfb (apt install xvfb), "
        "or set ODA_FILE_CONVERTER and XVFB_BIN environment variables."
    )


def check_converter_readiness(
    env: Mapping[str, str] | None = None,
    is_win: bool | None = None,
) -> dict[str, Any]:
    """Return a structured readiness report for DWG conversion tools."""
    win = _is_windows(is_win)
    oda = find_oda(env=env, is_win=win)
    xvfb = find_xvfb(env=env, is_win=win)
    xvfb_required = not win

    if not oda:
        return {
            "ok": False,
            "error_code": CONVERTER_NOT_FOUND,
            "platform": "windows" if win else "posix",
            "oda_file_converter": None,
            "xvfb": xvfb,
            "xvfb_required": xvfb_required,
            "message": "ODA File Converter was not found; native DWG conversion requires ODA File Converter.",
            "hint": _oda_install_hint(win),
        }
    if xvfb_required and not xvfb:
        return {
            "ok": False,
            "error_code": CONVERTER_NOT_FOUND,
            "platform": "posix",
            "oda_file_converter": oda,
            "xvfb": None,
            "xvfb_required": True,
            "message": "Xvfb was not found; headless ODA File Converter on Linux/POSIX requires Xvfb.",
            "hint": "Install Xvfb (e.g. 'sudo apt install xvfb') or set the XVFB_BIN environment variable.",
        }
    return {
        "ok": True,
        "error_code": None,
        "platform": "windows" if win else "posix",
        "oda_file_converter": oda,
        "xvfb": xvfb,
        "xvfb_required": xvfb_required,
        "message": "DWG converter is ready.",
        "hint": None,
    }


def detect_cad_content_format(path: str | Path) -> dict[str, Any]:
    """Inspect file magic bytes to classify DWG vs ASCII DXF vs binary DXF."""
    p = Path(path)
    try:
        with p.open("rb") as fh:
            head = fh.read(4096)
    except OSError as exc:
        return {"format": "unreadable", "dwg_version": None, "header": None, "error": str(exc)}

    if not head:
        return {"format": "empty", "dwg_version": None, "header": None, "error": "File is empty."}

    magic6 = head[:6]
    if _DWG_HEADER_RE.match(magic6):
        return {
            "format": "dwg",
            "dwg_version": VERSION_MAP.get(magic6),
            "header": magic6.decode("ascii", errors="ignore"),
            "error": None,
        }

    if head.startswith(_BINARY_DXF_MAGIC):
        return {"format": "dxf_binary", "dwg_version": None, "header": "AutoCAD Binary DXF", "error": None}

    # ASCII DXF starts with group-code pairs (usually 0/SECTION or 999/comment).
    try:
        text = head.decode("utf-8", errors="ignore")
    except Exception:
        text = ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() != ""]
    if len(lines) >= 2:
        code0, val0 = lines[0], lines[1].upper()
        if code0 == "0" and val0 in {"SECTION", "EOF"}:
            return {"format": "dxf_ascii", "dwg_version": None, "header": f"0/{val0}", "error": None}
        if code0 == "999" and any(ln.upper() == "SECTION" for ln in lines[:12]):
            return {"format": "dxf_ascii", "dwg_version": None, "header": "999/SECTION", "error": None}

    return {"format": "unknown", "dwg_version": None, "header": None, "error": "Unrecognized CAD file header."}


def dwg_version(path: str | Path) -> str | None:
    """Return AutoCAD version string (ACAD2018 etc.) from a DWG header, or None."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(6)
    except OSError:
        return None
    if head in VERSION_MAP:
        return VERSION_MAP[head]
    if _DWG_HEADER_RE.match(head):
        return "ACAD2018"
    return None


class VirtualDisplay:
    """Manage a private Xvfb display on Linux/POSIX."""

    def __init__(self, xvfb: str) -> None:
        self.xvfb = xvfb
        self.proc: subprocess.Popen | None = None

    def __enter__(self) -> str:
        for n in range(90, 140):
            lock = Path(f"/tmp/.X{n}-lock")
            sock = Path(f"/tmp/.X11-unix/X{n}")
            if lock.exists() or sock.exists():
                continue
            proc = subprocess.Popen(
                [self.xvfb, f":{n}", "-screen", "0", "1280x1024x24", "-nolisten", "tcp"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            for _ in range(60):
                if sock.exists():
                    self.proc = proc
                    return f":{n}"
                if proc.poll() is not None:
                    break
                time.sleep(0.1)
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
        raise PipelineError(
            CONVERSION_FAILED,
            "Could not start a virtual X display (Xvfb) for the ODA File Converter.",
            hint="Verify Xvfb is installed and /tmp/.X11-unix is writable.",
        )

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()
        self.proc = None
        return False


def _validate_converted_output(path: Path, out_type: str) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise PipelineError(
            CONVERSION_FAILED,
            f"ODA File Converter produced an empty or missing {out_type} file.",
        )
    fmt_info = detect_cad_content_format(path)
    if out_type.upper() == "DWG" and fmt_info["format"] != "dwg":
        raise PipelineError(
            CONVERSION_FAILED,
            f"ODA conversion output is not a valid DWG file (detected format: {fmt_info['format']}).",
        )
    if out_type.upper() == "DXF" and fmt_info["format"] not in {"dxf_ascii", "dxf_binary"}:
        raise PipelineError(
            CONVERSION_FAILED,
            f"ODA conversion output is not a valid DXF file (detected format: {fmt_info['format']}).",
        )


def _convert(
    src: str | Path,
    dst: str | Path,
    out_type: str,
    version: str,
    *,
    timeout: float = 600.0,
    metrics: Any = None,
    is_win: bool | None = None,
) -> dict[str, Any]:
    win = _is_windows(is_win)
    src_path, dst_path = Path(src).resolve(), Path(dst).resolve()
    if not src_path.is_file():
        raise PipelineError(
            INVALID_DWG_DXF,
            f"Source CAD file does not exist for conversion: {src_path}",
        )

    readiness = check_converter_readiness(is_win=win)
    if not readiness["ok"]:
        raise PipelineError(
            readiness["error_code"] or CONVERTER_NOT_FOUND,
            readiness["message"],
            hint=readiness["hint"],
        )
    oda = readiness["oda_file_converter"]
    xvfb = readiness["xvfb"]

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    in_ext = src_path.suffix[1:].lower() if src_path.suffix.startswith(".") else ""
    if in_ext not in {"dwg", "dxf"}:
        raise PipelineError(
            INVALID_DWG_DXF,
            f"Unsupported CAD extension for conversion: {src_path.suffix!r}",
        )

    base = PROJECT_ROOT / ".tmp" / "conversion" / f"{uuid.uuid4().hex[:10]}"
    in_dir, out_dir = base / "in", base / "out"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    # Use a simple ASCII filename inside the isolated temp dir so ODA glob filters
    # behave identically across Windows and case-sensitive Linux filesystems.
    staged_in = in_dir / f"source.{in_ext}"
    start = time.perf_counter()
    try:
        shutil.copy2(src_path, staged_in)
        env = os.environ.copy()
        cmd = [oda, str(in_dir), str(out_dir), version, out_type, "0", "1", f"*.{in_ext}"]
        if win:
            proc = run_command(cmd, cwd=base, env=env, timeout=timeout, metrics=metrics, stage="dwg_conversion_s")
        else:
            with VirtualDisplay(xvfb) as display:
                env["DISPLAY"] = display
                env["QT_QPA_PLATFORM"] = "xcb"
                proc = run_command(cmd, cwd=base, env=env, timeout=timeout, metrics=metrics, stage="dwg_conversion_s")

        produced = sorted(
            p for p in out_dir.iterdir()
            if p.is_file() and p.suffix.lower() == f".{out_type.lower()}" and p.stat().st_size > 0
        )
        if not proc["ok"] or not produced:
            detail_tail = ((proc.get("stdout") or "")[-400:] + " " + (proc.get("stderr") or "")[-400:]).strip()
            err_msg = proc.get("error") or detail_tail or "No output file produced."
            raise PipelineError(
                CONVERSION_FAILED,
                f"ODA File Converter failed (rc={proc.get('returncode')}): {err_msg}",
                details={"returncode": proc.get("returncode"), "timed_out": proc.get("timed_out", False)},
            )
        _validate_converted_output(produced[0], out_type)
        shutil.copy2(produced[0], dst_path)
        duration_s = round(time.perf_counter() - start, 6)
        return {
            "tool": oda,
            "method": "ODAFileConverter",
            "platform": "windows" if win else "posix",
            "version": version,
            "bytes": dst_path.stat().st_size,
            "duration_s": duration_s,
            "from": str(src_path),
            "to": str(dst_path),
        }
    finally:
        shutil.rmtree(base, ignore_errors=True)


def dwg_to_dxf(src: str | Path, dst: str | Path, *, metrics: Any = None, timeout: float = 600.0) -> dict[str, Any]:
    fmt = detect_cad_content_format(src)
    if fmt["format"] != "dwg":
        raise PipelineError(
            INVALID_DWG_DXF,
            f"Expected a native DWG file for DWG->DXF conversion, got detected format '{fmt['format']}'.",
            details={"path": str(src), "detected_format": fmt["format"]},
        )
    version = fmt.get("dwg_version") or "ACAD2018"
    return _convert(src, dst, "DXF", version, timeout=timeout, metrics=metrics)


def dxf_to_dwg(
    src: str | Path,
    dst: str | Path,
    version: str | None = None,
    *,
    metrics: Any = None,
    timeout: float = 600.0,
) -> dict[str, Any]:
    fmt = detect_cad_content_format(src)
    if fmt["format"] not in {"dxf_ascii", "dxf_binary"}:
        raise PipelineError(
            INVALID_DWG_DXF,
            f"Expected a valid DXF file for DXF->DWG conversion, got detected format '{fmt['format']}'.",
            details={"path": str(src), "detected_format": fmt["format"]},
        )
    if version is None:
        version = (dwg_version(dst) if Path(dst).exists() else None) or "ACAD2018"
    return _convert(src, dst, "DWG", version, timeout=timeout, metrics=metrics)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input")
    ap.add_argument("--output", required=True)
    ap.add_argument("--to-dwg", action="store_true")
    ap.add_argument("--version", default=None)
    args = ap.parse_args()
    try:
        if args.to_dwg:
            result = dxf_to_dwg(args.input, args.output, args.version)
        else:
            result = dwg_to_dxf(args.input, args.output)
        print(json.dumps({"ok": True, **result}, indent=2))
    except PipelineError as exc:
        print(json.dumps(exc.to_dict(), indent=2))
        raise SystemExit(exit_code_for(exc.code))


if __name__ == "__main__":
    main()
