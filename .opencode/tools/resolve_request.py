#!/usr/bin/env python3
"""Resolve a raw user message into PDF path, drawing path and prompt.

Supports Windows drive paths, UNC paths, POSIX absolute/home paths, relative
paths (resolved against --base-dir or cwd), quoted paths with spaces, and
adjacent quoted paths.

Usage:
    python .opencode/tools/resolve_request.py --raw '"/path/input.pdf" "/path/drawing.dwg" Detail F1'
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

EXT = (".pdf", ".dxf", ".dwg")
_WINDOWS_ABS_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")


def _is_windows_abs(value: str) -> bool:
    return bool(_WINDOWS_ABS_RE.match(value))


def _resolve_path_str(raw_path: str, base_dir: Path | None = None) -> str:
    cleaned = raw_path.strip()
    if not cleaned:
        return ""
    if _is_windows_abs(cleaned) and os.name != "nt":
        return cleaned
    p = Path(cleaned).expanduser()
    if not p.is_absolute():
        base = base_dir if base_dir is not None else Path.cwd().resolve()
        p = base / p
    return str(p.resolve(strict=False))


def _exists_file(raw_path: str, resolved: str) -> bool:
    if not raw_path:
        return False
    if _is_windows_abs(raw_path) and os.name != "nt":
        return False
    try:
        return Path(resolved).is_file()
    except OSError:
        return False


def _extract_paths(raw: str) -> list[str]:
    found: list[str] = []
    spans: list[tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(not (end <= s or start >= e) for s, e in spans)

    # 1. Quoted paths first (handles spaces and adjacent quotes like 'a.dwg''b.pdf').
    for m in re.finditer(r'"([^"]+)"|\'([^\']+)\'', raw):
        value = (m.group(1) or m.group(2) or "").strip()
        if value.lower().endswith(EXT):
            found.append(value)
            spans.append(m.span())

    # 2. Unquoted anchored paths: Windows drive, UNC, POSIX absolute, or ~/.
    anchored_re = re.compile(
        r"(?:^|(?<=[\s,;\"']))(?P<path>(?:[A-Za-z]:[\\/]|\\\\|~[\\/]|/)[^\n\r]*?\.(?:pdf|dxf|dwg))(?=$|[\s,;\"'])",
        re.I,
    )
    for m in anchored_re.finditer(raw):
        if _overlaps(*m.span("path")):
            continue
        value = m.group("path").strip().strip("\"'")
        if value.lower().endswith(EXT):
            found.append(value)
            spans.append(m.span("path"))

    # 3. Unquoted single-token relative paths (e.g. ./in.pdf, inputs\plan.dwg, plan.dxf).
    rel_re = re.compile(
        r"(?P<path>(?:\.\.?[\\/])?[^\s\"'<>|]+?\.(?:pdf|dxf|dwg))(?=$|[\s,;\"'])",
        re.I,
    )
    for m in rel_re.finditer(raw):
        if _overlaps(*m.span("path")):
            continue
        value = m.group("path").strip().strip("\"'")
        if value.lower().endswith(EXT):
            found.append(value)
            spans.append(m.span("path"))

    return found


def resolve(raw: str, base_dir: str | Path | None = None) -> dict[str, Any]:
    """Parse a raw user message into normalized PDF/drawing paths and prompt."""
    text = str(raw or "").strip()
    base = Path(base_dir).expanduser().resolve() if base_dir is not None else Path.cwd().resolve()
    found = _extract_paths(text)

    raw_pdf = next((p for p in found if p.lower().endswith(".pdf")), None)
    raw_drawing = next((p for p in found if p.lower().endswith((".dxf", ".dwg"))), None)

    prompt = text
    for p in found:
        prompt = prompt.replace(f'"{p}"', " ").replace(f"'{p}'", " ").replace(p, " ")
    prompt = re.sub(r"^[\s,;:\-]+|[\s,;:\-]+$", "", prompt)
    prompt = re.sub(r"\s+", " ", prompt).strip()

    pdf = _resolve_path_str(raw_pdf, base) if raw_pdf else None
    drawing = _resolve_path_str(raw_drawing, base) if raw_drawing else None
    resolved_all = [_resolve_path_str(p, base) for p in found]

    return {
        "pdf": pdf,
        "drawing": drawing,
        "raw_pdf": raw_pdf,
        "raw_drawing": raw_drawing,
        "base_dir": str(base),
        "prompt": prompt,
        "found_paths": resolved_all,
        "pdf_exists": _exists_file(raw_pdf, pdf) if raw_pdf and pdf else False,
        "drawing_exists": _exists_file(raw_drawing, drawing) if raw_drawing and drawing else False,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--raw", required=True)
    ap.add_argument("--base-dir", default=None, help="Base directory for relative paths (default: cwd)")
    args = ap.parse_args()
    print(json.dumps(resolve(args.raw, base_dir=args.base_dir), indent=2))


if __name__ == "__main__":
    main()
