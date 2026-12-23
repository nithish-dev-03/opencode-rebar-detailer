#!/usr/bin/env python3
"""DWG <-> DXF conversion using the ODA File Converter (with a private Xvfb).

The converter is looked up from (in order): ODA_FILE_CONVERTER env var,
PATH, ~/.local/opt/oda-file-converter, /opt/oda-file-converter.
A virtual X display is started automatically from Xvfb (XVFB_BIN env var,
PATH, ~/.local/opt/xvfb).

Usage:
    python3 convert_dwg.py <input.dwg> --output <output.dxf>
    python3 convert_dwg.py <input.dxf> --output <output.dwg> --to-dwg
"""
import argparse
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
VERSION_MAP = {
    b"AC1015": "ACAD2000",
    b"AC1018": "ACAD2004",
    b"AC1021": "ACAD2007",
    b"AC1024": "ACAD2010",
    b"AC1027": "ACAD2013",
    b"AC1032": "ACAD2018",
}


def _first_existing(candidates):
    for c in candidates:
        if not c:
            continue
        p = Path(c).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def find_oda():
    env = os.environ.get("ODA_FILE_CONVERTER")
    return _first_existing([
        env,
        shutil.which("ODAFileConverter"),
        shutil.which("ODAFileConverterApp"),
        Path.home() / ".local/opt/oda-file-converter/ODAFileConverter",
        Path("/opt/oda-file-converter/ODAFileConverter"),
        Path("/usr/bin/ODAFileConverter"),
    ])


def find_xvfb():
    env = os.environ.get("XVFB_BIN")
    return _first_existing([
        env,
        shutil.which("Xvfb"),
        Path.home() / ".local/opt/xvfb/Xvfb",
        Path("/usr/bin/Xvfb"),
    ])


def dwg_version(path):
    """AutoCAD version string (ACAD2018 etc.) from a DWG header."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(6)
    except OSError:
        return "ACAD2018"
    return VERSION_MAP.get(head, "ACAD2018")


class VirtualDisplay:
    def __init__(self, xvfb):
        self.xvfb = xvfb
        self.proc = None

    def __enter__(self):
        for n in range(90, 140):
            lock = Path(f"/tmp/.X{n}-lock")
            sock = Path(f"/tmp/.X11-unix/X{n}")
            if lock.exists() or sock.exists():
                continue
            proc = subprocess.Popen(
                [self.xvfb, f":{n}", "-screen", "0", "1280x1024x24", "-nolisten", "tcp"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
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
        raise RuntimeError("Could not start a virtual X display for the ODA File Converter.")

    def __exit__(self, exc_type, exc, tb):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                self.proc.kill()
        self.proc = None
        return False


def _convert(src, dst, out_type, version):
    src, dst = Path(src).resolve(), Path(dst).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    oda = find_oda()
    if not oda:
        raise RuntimeError(
            "ODA File Converter was not found. Install it under "
            "~/.local/opt/oda-file-converter or set ODA_FILE_CONVERTER."
        )
    xvfb = find_xvfb()
    if not xvfb:
        raise RuntimeError(
            "Xvfb was not found (needed by ODA File Converter). Install it or set XVFB_BIN."
        )
    base = PROJECT_ROOT / ".tmp" / "conversion" / f"{src.stem}-{uuid.uuid4().hex[:8]}"
    in_dir, out_dir = base / "in", base / "out"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(src, in_dir / src.name)
        env = os.environ.copy()
        with VirtualDisplay(xvfb) as display:
            env["DISPLAY"] = display
            env["QT_QPA_PLATFORM"] = "xcb"
            cmd = [oda, str(in_dir), str(out_dir), version, out_type, "0", "1", f"*.{src.suffix[1:].lower()}"]
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600)
        produced = sorted(
            p for p in out_dir.iterdir()
            if p.is_file() and p.suffix.lower() == f".{out_type.lower()}" and p.stat().st_size > 0
        )
        if proc.returncode != 0 or not produced:
            tail = (proc.stdout or "")[-500:] + " " + (proc.stderr or "")[-500:]
            raise RuntimeError(f"ODA File Converter failed (rc={proc.returncode}): {tail.strip()}")
        shutil.copy2(produced[0], dst)
        return {"tool": oda, "method": "ODAFileConverter", "version": version, "bytes": dst.stat().st_size}
    finally:
        shutil.rmtree(base, ignore_errors=True)


def dwg_to_dxf(src, dst):
    version = dwg_version(src)
    info = _convert(src, dst, "DXF", version)
    info["from"] = str(Path(src).resolve())
    info["to"] = str(Path(dst).resolve())
    return info


def dxf_to_dwg(src, dst, version=None):
    if version is None:
        version = dwg_version(dst) if Path(dst).exists() else "ACAD2018"
    info = _convert(src, dst, "DWG", version)
    info["from"] = str(Path(src).resolve())
    info["to"] = str(Path(dst).resolve())
    return info


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input")
    ap.add_argument("--output", required=True)
    ap.add_argument("--to-dwg", action="store_true")
    ap.add_argument("--version", default=None)
    args = ap.parse_args()
    if args.to_dwg:
        result = dxf_to_dwg(args.input, args.output, args.version)
    else:
        result = dwg_to_dxf(args.input, args.output)
    print(result)


if __name__ == "__main__":
    main()
