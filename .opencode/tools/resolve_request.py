#!/usr/bin/env python3
"""Resolve a raw user message into PDF path, drawing path and prompt.

Usage:
    python3 resolve_request.py --raw '"/path/input.pdf" "/path/drawing.dwg" Detail F1 near the footing'
"""
import argparse
import json
import re
from pathlib import Path

EXT = (".pdf", ".dxf", ".dwg")


def resolve(raw):
    raw = raw.strip()
    found = []
    # Quoted paths first.
    for m in re.finditer(r'"([^"]+)"|\'([^\']+)\'', raw):
        value = (m.group(1) or m.group(2)).strip()
        if value.lower().endswith(EXT):
            found.append(value)
    if not found:
        # Unquoted paths: from / or ~ through the first drawing/pdf extension.
        for m in re.finditer(r"((?:/|~)[^\n\r]*?\.(?:pdf|dxf|dwg))\b", raw, re.I):
            found.append(m.group(1).strip().strip('"\''))
    pdf = next((p for p in found if p.lower().endswith(".pdf")), None)
    drawing = next((p for p in found if p.lower().endswith((".dxf", ".dwg"))), None)
    prompt = raw
    for p in found:
        prompt = prompt.replace(f'"{p}"', " ").replace(f"'{p}'", " ").replace(p, " ")
    prompt = re.sub(r"^[\s,;:\-]+|[\s,;:\-]+$", "", prompt)
    prompt = re.sub(r"\s+", " ", prompt).strip()
    return {
        "pdf": str(Path(pdf).expanduser().resolve()) if pdf else None,
        "drawing": str(Path(drawing).expanduser().resolve()) if drawing else None,
        "prompt": prompt,
        "found_paths": [str(Path(p).expanduser().resolve()) for p in found],
        "pdf_exists": bool(pdf and Path(pdf).expanduser().is_file()),
        "drawing_exists": bool(drawing and Path(drawing).expanduser().is_file()),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--raw", required=True)
    args = ap.parse_args()
    print(json.dumps(resolve(args.raw), indent=2))


if __name__ == "__main__":
    main()
