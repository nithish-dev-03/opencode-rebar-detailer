#!/usr/bin/env python3
"""Cross-platform input preflight validation for PDF schedules and DWG/DXF drawings.

Validates existence, readability, file content signatures (never trusting file
extensions alone), and converter readiness before any expensive CAD inspection
or pipeline execution runs. Never performs broad recursive filesystem searches.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from convert_dwg import check_converter_readiness, detect_cad_content_format  # noqa: E402
from errors import (  # noqa: E402
    CONVERTER_NOT_FOUND,
    ENVIRONMENT_NOT_READY,
    INPUT_FILE_NOT_FOUND,
    INVALID_DWG_DXF,
    INVALID_PDF,
    exit_code_for,
)
from telemetry import RunMetrics  # noqa: E402


def resolve_input_path(raw_path: str | Path, base_dir: str | Path | None = None) -> Path:
    """Resolve absolute, home-relative, or base_dir-relative path safely (spaces preserved)."""
    text = str(raw_path or "").strip()
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        if len(text) >= 2:
            text = text[1:-1].strip()
    p = Path(text).expanduser()
    if not p.is_absolute():
        base = Path(base_dir).expanduser().resolve() if base_dir is not None else Path.cwd().resolve()
        p = base / p
    return p.resolve(strict=False)


def validate_pdf(raw_path: str | Path, *, base_dir: str | Path | None = None) -> dict[str, Any]:
    """Validate PDF existence, readability, extension, and %PDF- signature."""
    path = resolve_input_path(raw_path, base_dir=base_dir)
    if not path.exists():
        return {
            "ok": False,
            "error_code": INPUT_FILE_NOT_FOUND,
            "path": str(path),
            "message": f"PDF file not found: {path}",
            "hint": "Ask the user for the exact PDF file path. Do not search unrelated directories or drives.",
        }
    if not path.is_file():
        return {
            "ok": False,
            "error_code": INVALID_PDF,
            "path": str(path),
            "message": f"PDF path is not a regular file: {path}",
            "hint": "Provide the path to a readable .pdf file.",
        }
    if path.suffix.lower() != ".pdf":
        return {
            "ok": False,
            "error_code": INVALID_PDF,
            "path": str(path),
            "message": f"Expected a .pdf file extension, got '{path.suffix}': {path}",
            "hint": "Verify you passed the PDF schedule path to --pdf.",
        }
    try:
        with path.open("rb") as fh:
            head = fh.read(1024)
    except OSError as exc:
        return {
            "ok": False,
            "error_code": INVALID_PDF,
            "path": str(path),
            "message": f"PDF file is not readable: {exc}",
            "hint": "Check file permissions and ensure the file is not locked by another program.",
        }
    if b"%PDF-" not in head:
        return {
            "ok": False,
            "error_code": INVALID_PDF,
            "path": str(path),
            "message": f"File does not appear to be a valid PDF (missing %PDF- header): {path}",
            "hint": "Supply a valid, uncorrupted PDF file.",
        }
    return {
        "ok": True,
        "error_code": None,
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "message": "PDF file is valid and readable.",
    }


def validate_drawing(
    raw_path: str | Path,
    *,
    base_dir: str | Path | None = None,
    check_converter: bool = True,
    is_win: bool | None = None,
) -> dict[str, Any]:
    """Validate DXF/DWG path, inspect true format signature, and check ODA when DWG."""
    path = resolve_input_path(raw_path, base_dir=base_dir)
    if not path.exists():
        return {
            "ok": False,
            "error_code": INPUT_FILE_NOT_FOUND,
            "path": str(path),
            "detected_format": None,
            "converter": None,
            "message": f"Drawing file not found: {path}",
            "hint": "Ask the user for the exact DXF or DWG file path. Do not search unrelated directories or drives.",
        }
    if not path.is_file():
        return {
            "ok": False,
            "error_code": INVALID_DWG_DXF,
            "path": str(path),
            "detected_format": None,
            "converter": None,
            "message": f"Drawing path is not a regular file: {path}",
            "hint": "Provide the path to a readable .dwg or .dxf file.",
        }
    ext = path.suffix.lower()
    if ext not in {".dxf", ".dwg"}:
        return {
            "ok": False,
            "error_code": INVALID_DWG_DXF,
            "path": str(path),
            "detected_format": None,
            "converter": None,
            "message": f"Expected a .dxf or .dwg drawing extension, got '{path.suffix}': {path}",
            "hint": "Supply a valid AutoCAD DXF or DWG file.",
        }

    fmt_info = detect_cad_content_format(path)
    detected = fmt_info["format"]
    if detected == "unreadable":
        return {
            "ok": False,
            "error_code": INVALID_DWG_DXF,
            "path": str(path),
            "detected_format": detected,
            "converter": None,
            "message": f"Drawing file is not readable: {fmt_info.get('error')}",
            "hint": "Check file permissions and ensure the drawing is not locked by AutoCAD.",
        }
    if ext == ".dxf" and detected == "dwg":
        return {
            "ok": False,
            "error_code": INVALID_DWG_DXF,
            "path": str(path),
            "detected_format": detected,
            "dwg_version": fmt_info.get("dwg_version"),
            "converter": None,
            "message": (
                f"File '{path.name}' has a .dxf extension but contains native DWG data "
                f"({fmt_info.get('header')}). Refusing to pass native DWG content to ezdxf."
            ),
            "hint": "Rename the file to .dwg or convert it properly using ODA File Converter.",
        }
    if ext == ".dwg" and detected != "dwg":
        return {
            "ok": False,
            "error_code": INVALID_DWG_DXF,
            "path": str(path),
            "detected_format": detected,
            "converter": None,
            "message": (
                f"File '{path.name}' has a .dwg extension but does not have a valid DWG header "
                f"(detected format: {detected})."
            ),
            "hint": "Verify the drawing file is a valid AutoCAD DWG file (not renamed DXF or corrupted).",
        }
    if ext == ".dxf" and detected not in {"dxf_ascii", "dxf_binary"}:
        return {
            "ok": False,
            "error_code": INVALID_DWG_DXF,
            "path": str(path),
            "detected_format": detected,
            "converter": None,
            "message": f"File '{path.name}' does not appear to be a valid DXF file (detected format: {detected}).",
            "hint": "Export or re-save the drawing as a valid ASCII or binary DXF file.",
        }

    converter_report = None
    if detected == "dwg" and check_converter:
        converter_report = check_converter_readiness(is_win=is_win)
        if not converter_report["ok"]:
            return {
                "ok": False,
                "error_code": converter_report["error_code"] or CONVERTER_NOT_FOUND,
                "path": str(path),
                "detected_format": detected,
                "dwg_version": fmt_info.get("dwg_version"),
                "size_bytes": path.stat().st_size,
                "converter": converter_report,
                "message": converter_report["message"],
                "hint": converter_report["hint"],
            }

    return {
        "ok": True,
        "error_code": None,
        "path": str(path),
        "extension": ext,
        "detected_format": detected,
        "dwg_version": fmt_info.get("dwg_version"),
        "size_bytes": path.stat().st_size,
        "is_dwg": detected == "dwg",
        "converter": converter_report,
        "message": "Drawing file is valid and ready.",
    }


def run_preflight(
    pdf_path: str | Path,
    drawing_path: str | Path,
    *,
    base_dir: str | Path | None = None,
    config_path: str | Path | None = None,
    check_converter: bool = True,
    is_win: bool | None = None,
    metrics: RunMetrics | None = None,
) -> dict[str, Any]:
    """Run all input validations and return a single structured preflight report."""
    run_metrics = metrics or RunMetrics()
    cfg_file = resolve_input_path(config_path, base_dir=base_dir) if config_path else (PROJECT_ROOT / "config.md")

    with run_metrics.measure("file_validation_s"):
        pdf_res = validate_pdf(pdf_path, base_dir=base_dir)
        drawing_res = validate_drawing(
            drawing_path,
            base_dir=base_dir,
            check_converter=check_converter,
            is_win=is_win,
        )
        cfg_ok = cfg_file.is_file()

    error_code = None
    message = "All inputs passed preflight validation."
    hint = None
    if not pdf_res["ok"]:
        error_code = pdf_res["error_code"]
        message = pdf_res["message"]
        hint = pdf_res.get("hint")
    elif not drawing_res["ok"]:
        error_code = drawing_res["error_code"]
        message = drawing_res["message"]
        hint = drawing_res.get("hint")
    elif not cfg_ok:
        error_code = ENVIRONMENT_NOT_READY
        message = f"Layer config file not found: {cfg_file}"
        hint = "Ensure config.md exists at the project root or pass a valid --config path."

    ok = error_code is None
    return {
        "ok": ok,
        "status": "preflight_passed" if ok else error_code.lower(),
        "error_code": error_code,
        "retryable": False if not ok else None,
        "message": message,
        "hint": hint,
        "pdf": pdf_res,
        "drawing": drawing_res,
        "converter": drawing_res.get("converter"),
        "config": {"ok": cfg_ok, "path": str(cfg_file)},
        "timings": run_metrics.timings_dict(),
        "counters": run_metrics.counters_dict(),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pdf", required=True, help="Path to PDF schedule")
    ap.add_argument("--drawing", required=True, help="Path to DXF or DWG drawing")
    ap.add_argument("--base-dir", default=None, help="Base directory for relative paths (default: cwd)")
    ap.add_argument("--config", default=None, help="Path to config.md (default: project root config.md)")
    ap.add_argument("--skip-converter-check", action="store_true", help="Skip ODA converter discovery for DWG")
    args = ap.parse_args()

    report = run_preflight(
        args.pdf,
        args.drawing,
        base_dir=args.base_dir,
        config_path=args.config,
        check_converter=not args.skip_converter_check,
    )
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["ok"] else exit_code_for(report["error_code"]))


if __name__ == "__main__":
    main()
