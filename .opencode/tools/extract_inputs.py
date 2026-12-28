#!/usr/bin/env python3
"""Minimal input helpers: PDF text extraction and foundation-schedule parsing."""
from __future__ import annotations

import json
import re
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from errors import DEPENDENCY_MISSING, INVALID_PDF, exit_code_for  # noqa: E402
from subprocess_runner import run_command  # noqa: E402

try:
    from pypdf import PdfReader
except Exception:  # pragma: no cover
    PdfReader = None


def safe_json(obj):
    return json.dumps(obj, indent=2, default=str)


def _normalize_lines(text):
    """Collapse the huge runs of padding whitespace pdftotext -layout produces."""
    return "\n".join(" ".join(line.split()) for line in text.splitlines())


def extract_pdf(path, *, metrics=None, timeout=240.0):
    """Extract text from a PDF, preferring pdftotext -layout for tables.

    Uses cross-platform subprocess execution (no shell=True, explicit timeout).
    Falls back cleanly to pypdf when pdftotext is absent or fails.
    """
    pdf_path = Path(path).expanduser().resolve()
    start = time.perf_counter()
    info = {
        "file": str(pdf_path),
        "pages": 0,
        "text": "",
        "error": None,
        "error_code": None,
        "method": None,
        "warnings": [],
        "duration_s": 0.0,
    }
    pdftotext_bin = shutil.which("pdftotext")
    if pdftotext_bin:
        proc = run_command(
            [pdftotext_bin, "-layout", str(pdf_path), "-"],
            cwd=pdf_path.parent if pdf_path.parent.is_dir() else None,
            timeout=timeout,
            metrics=metrics,
        )
        if proc["ok"] and proc["stdout"].strip():
            info["text"] = _normalize_lines(proc["stdout"])
            info["method"] = "pdftotext -layout"
            pdfinfo_bin = shutil.which("pdfinfo")
            if pdfinfo_bin:
                p = run_command(
                    [pdfinfo_bin, str(pdf_path)],
                    cwd=pdf_path.parent if pdf_path.parent.is_dir() else None,
                    timeout=30.0,
                    metrics=metrics,
                )
                if p["ok"]:
                    m = re.search(r"^Pages:\s+(\d+)", p["stdout"] or "", re.M)
                    if m:
                        info["pages"] = int(m.group(1))
            info["duration_s"] = round(time.perf_counter() - start, 6)
            return info
        reason = proc.get("error") or (proc.get("stderr") or "").strip()[:300]
        if reason:
            info["warnings"].append(f"pdftotext failed: {reason}")
            info["error"] = reason

    try:
        if PdfReader is None:
            info["error_code"] = DEPENDENCY_MISSING
            raise RuntimeError("Neither pdftotext nor pypdf is available")
        reader = PdfReader(str(pdf_path))
        info["pages"] = len(reader.pages)
        info["text"] = _normalize_lines("\n".join(p.extract_text() or "" for p in reader.pages))
        info["method"] = "pypdf"
        if info["text"].strip():
            info["error"] = None
            info["error_code"] = None
        else:
            info["error"] = "PDF extracted empty text (may be scanned or image-only)."
            info["error_code"] = INVALID_PDF
    except Exception as exc:
        info["error"] = str(exc)
        if info["error_code"] is None:
            info["error_code"] = INVALID_PDF
    info["duration_s"] = round(time.perf_counter() - start, 6)
    return info


NONE_TOKENS = {"-", "--", "---", "—", "–", "N/A", "NA", "N.A.", "N.A", "NIL", "NONE", "NOT APPLICABLE"}


def is_none_token(token):
    """True when a schedule cell explicitly says there is no bar (e.g. '-', N/A)."""
    if token is None:
        return False
    return str(token).strip().upper() in NONE_TOKENS


def parse_bar_spec(token):
    """Parse reinforcement tokens like T12@150, 12@150, T12-150, 12 dia @ 150.

    Returns ``None`` for blank/explicitly-empty cells or unparseable tokens.
    If only a diameter is present, ``spacing_mm`` is returned as ``None`` so the
    caller can flag the missing spacing instead of inventing a value.
    """
    if token is None:
        return None
    t = str(token).strip().upper().replace(" ", "")
    if not t or is_none_token(token):
        return None
    m = re.match(r"^([TRDB])?(\d+(?:\.\d+)?)(?:@|[-/])(\d+(?:\.\d+)?)$", t)
    if m:
        return {"dia_mm": float(m.group(2)), "spacing_mm": float(m.group(3))}
    m = re.match(r"^([TRDB])?(\d+(?:\.\d+)?)$", t)
    if m:
        return {"dia_mm": float(m.group(2)), "spacing_mm": None}
    return None


def parse_footing_schedule(text):
    """Find foundation schedule rows: Mark Width Length Thickness bottom-long bottom-short top-long top-short.

    Raw reinforcement cell tokens are preserved (``*_token``) so missing or
    explicitly-empty cells can be distinguished from values that failed to parse.
    No missing reinforcement value is copied from another column.
    """
    rows = []
    token_re = re.compile(r"\b([A-Za-z]{1,4}\d{1,4}[A-Za-z]?)\b")
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if not line:
            continue
        tokens = line.split()
        for i, tok in enumerate(tokens):
            if not token_re.fullmatch(tok):
                continue
            rest = tokens[i + 1:]
            if len(rest) < 3:
                continue
            try:
                w, l, t = float(rest[0]), float(rest[1]), float(rest[2])
            except ValueError:
                continue
            if not (100 <= w <= 20000 and 100 <= l <= 20000 and 50 <= t <= 5000):
                continue

            def cell(index):
                return rest[index] if index < len(rest) else None

            b_long_tok = cell(3)
            b_short_tok = cell(4)
            t_long_tok = cell(5)
            t_short_tok = cell(6)
            rows.append({
                "member": tok,
                "width_mm": w,
                "length_mm": l,
                "thickness_mm": t,
                "bottom_long": parse_bar_spec(b_long_tok),
                "bottom_short": parse_bar_spec(b_short_tok),
                "top_long": parse_bar_spec(t_long_tok),
                "top_short": parse_bar_spec(t_short_tok),
                "bottom_long_token": b_long_tok,
                "bottom_short_token": b_short_tok,
                "top_long_token": t_long_tok,
                "top_short_token": t_short_tok,
            })
            break
    return rows


def parse_bbs_rows(text, member):
    """Parse simple bar bending schedule rows for a member from extracted PDF text.

    Looks for lines like: ``Footing F1  32  T12  21  1820  1  10  10  0.888  16.16``.
    Returns a list of dicts; never invents rows when the PDF has no BBS table.
    """
    out = []
    wanted = str(member or "").strip().upper()
    if not wanted:
        return out
    for raw in (text or "").splitlines():
        line = " ".join(raw.split())
        if not line:
            continue
        tokens = line.split()
        idx = None
        for i, tok in enumerate(tokens):
            if tok.strip(",;:").upper() == wanted and i > 0:
                prev = tokens[i - 1].lower()
                if prev in {"footing", "ftg", "foundation", "pad", "isolated"} or i == 0:
                    idx = i
                    break
        if idx is None:
            continue
        rest = tokens[idx + 1:]
        if len(rest) < 8:
            continue
        mark_tok, dia_tok = rest[0], rest[1]
        if not re.fullmatch(r"\d{1,4}", mark_tok):
            continue
        mdia = re.fullmatch(r"[TBRD]?(\d+(?:\.\d+)?)", dia_tok.upper())
        if not mdia:
            continue
        # shape code token then numeric columns: length, no. members, bars/member, total, kg/m, weight
        nums = []
        for tok in rest[2:]:
            if re.fullmatch(r"-?\d+(?:\.\d+)?", tok):
                nums.append(float(tok))
        if len(nums) < 5:
            continue
        # Drop the shape code (first numeric token, usually 1-3 digits) if there are at least 6 numbers
        cols = nums[1:] if len(nums) >= 6 else nums
        if len(cols) < 4:
            continue
        length_mm = cols[0]
        if not (200 <= length_mm <= 20000):
            continue
        total = int(cols[-3]) if len(cols) >= 5 else None
        kgm = cols[-2] if len(cols) >= 5 else None
        weight = cols[-1] if len(cols) >= 5 else None
        out.append({
            "member": wanted,
            "mark": str(mark_tok),
            "dia_mm": float(mdia.group(1)),
            "length_mm": length_mm,
            "total": total,
            "kg_per_m": kgm,
            "weight_kg": weight,
        })
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: extract_inputs.py <pdf>")
    info = extract_pdf(sys.argv[1])
    ok = not info["error_code"]
    print(json.dumps({
        "ok": ok,
        "error_code": info["error_code"],
        "file": info["file"],
        "pages": info["pages"],
        "method": info["method"],
        "duration_s": info["duration_s"],
        "warnings": info["warnings"],
        "error": info["error"],
        "rows": parse_footing_schedule(info["text"]) if info["text"] else [],
    }, indent=2))
    if not ok:
        raise SystemExit(exit_code_for(info["error_code"]))
