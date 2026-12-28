#!/usr/bin/env python3
"""Unified, shell-independent CLI entrypoint for opencode-rebar-detailer.

Run through the project virtual environment Python:
  - Windows: .venv\\Scripts\\python.exe -m rebar_detailer <command>
  - Linux:   .venv/bin/python -m rebar_detailer <command>

Commands:
  doctor     Detect OS/shell, validate .venv, Python version, deps, and external tools.
  preflight  Validate PDF, DWG/DXF content format, config.md, and ODA availability.
  resolve    Parse a raw user message into PDF path, drawing path, and prompt.
  layers     Display active config.md layer mapping and build_template flag.
  extract    Extract text/schedule rows from a PDF schedule.
  convert    Convert DWG <-> DXF via ODA File Converter.
  run        Run the full workflow: bootstrap -> preflight -> pipeline -> JSON report.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = PROJECT_ROOT / ".opencode" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from env_bootstrap import inspect_environment  # noqa: E402
from errors import (  # noqa: E402
    PIPELINE_FAILED,
    PipelineError,
    error_payload,
    exit_code_for,
)
from input_preflight import run_preflight  # noqa: E402
from resolve_request import resolve  # noqa: E402
from telemetry import RunMetrics  # noqa: E402


def _emit(payload: dict) -> None:
    print(json.dumps(payload, indent=2))


def _ensure_env(metrics: RunMetrics, allow_system_python: bool | None = None) -> dict | None:
    """Validate environment once; return error report dict if not ready, else None."""
    env_report = inspect_environment(
        project_root=PROJECT_ROOT,
        allow_system_python=allow_system_python,
        metrics=metrics,
    )
    if not env_report["ok"]:
        return env_report
    return None


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = inspect_environment(
        project_root=args.project_root or PROJECT_ROOT,
        allow_system_python=args.allow_system_python,
    )
    _emit(report)
    return 0 if report["ok"] else exit_code_for(report["error_code"])


def _cmd_resolve(args: argparse.Namespace) -> int:
    result = resolve(args.raw, base_dir=args.base_dir)
    ok = bool(result.get("pdf") and result.get("drawing"))
    _emit({"ok": ok, **result})
    return 0 if ok else 1


def _cmd_preflight(args: argparse.Namespace) -> int:
    metrics = RunMetrics()
    if args.raw:
        r = resolve(args.raw, base_dir=args.base_dir)
        pdf, drawing = r.get("pdf"), r.get("drawing")
        if not pdf or not drawing:
            _emit(error_payload(
                PIPELINE_FAILED,
                "Could not find both a PDF path and a DXF/DWG path in the message.",
                hint="Pass --pdf and --drawing explicitly, or include both paths in --raw.",
                timings=metrics.timings_dict(),
                counters=metrics.counters_dict(),
            ))
            return exit_code_for(PIPELINE_FAILED)
    else:
        pdf, drawing = args.pdf, args.drawing
    if not pdf or not drawing:
        _emit(error_payload(
            PIPELINE_FAILED,
            "Provide --pdf and --drawing, or --raw with both paths.",
            timings=metrics.timings_dict(),
            counters=metrics.counters_dict(),
        ))
        return exit_code_for(PIPELINE_FAILED)

    report = run_preflight(
        pdf,
        drawing,
        base_dir=args.base_dir,
        config_path=args.config,
        check_converter=not args.skip_converter_check,
        metrics=metrics,
    )
    _emit(report)
    return 0 if report["ok"] else exit_code_for(report["error_code"])


def _cmd_layers(args: argparse.Namespace) -> int:
    from layer_config import build_template_enabled, load_layer_config

    cfg, path = load_layer_config(args.config)
    _emit({
        "ok": True,
        "path": str(path),
        "settings": cfg.get("settings", {}),
        "build_template": build_template_enabled(cfg),
        "layers": cfg["layers"],
        "objects": cfg["objects"],
    })
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    metrics = RunMetrics()
    from extract_inputs import extract_pdf, parse_footing_schedule
    from input_preflight import validate_pdf

    check = validate_pdf(args.pdf, base_dir=args.base_dir)
    if not check["ok"]:
        _emit(error_payload(
            check["error_code"],
            check["message"],
            hint=check.get("hint"),
            timings=metrics.timings_dict(),
            counters=metrics.counters_dict(),
        ))
        return exit_code_for(check["error_code"])

    with metrics.measure("document_extraction_s"):
        info = extract_pdf(check["path"], metrics=metrics)
    ok = not info["error_code"]
    _emit({
        "ok": ok,
        "error_code": info["error_code"],
        "file": info["file"],
        "pages": info["pages"],
        "method": info["method"],
        "duration_s": info["duration_s"],
        "warnings": info["warnings"],
        "error": info["error"],
        "rows": parse_footing_schedule(info["text"]) if info["text"] else [],
        "timings": metrics.timings_dict(),
        "counters": metrics.counters_dict(),
    })
    return 0 if ok else exit_code_for(info["error_code"])


def _cmd_convert(args: argparse.Namespace) -> int:
    metrics = RunMetrics()
    from convert_dwg import dwg_to_dxf, dxf_to_dwg

    try:
        if args.to_dwg:
            res = dxf_to_dwg(args.input, args.output, args.version, metrics=metrics)
        else:
            res = dwg_to_dxf(args.input, args.output, metrics=metrics)
        _emit({"ok": True, **res, "timings": metrics.timings_dict(), "counters": metrics.counters_dict()})
        return 0
    except PipelineError as exc:
        _emit(exc.to_dict(timings=metrics.timings_dict(), counters=metrics.counters_dict()))
        return exit_code_for(exc.code)


def _cmd_run(args: argparse.Namespace) -> int:
    metrics = RunMetrics()
    # Step 1 & 2: Environment bootstrap & dependency validation BEFORE importing ezdxf.
    if not args.skip_env_check:
        env_err = _ensure_env(metrics, allow_system_python=args.allow_system_python)
        if env_err is not None:
            _emit(env_err)
            return exit_code_for(env_err["error_code"])

    # Step 3: Resolve paths.
    if args.raw:
        r = resolve(args.raw, base_dir=args.base_dir)
        pdf, drawing, prompt = r.get("pdf"), r.get("drawing"), r.get("prompt", "")
        if not pdf or not drawing:
            _emit(error_payload(
                PIPELINE_FAILED,
                "Could not find both a PDF path and a DXF/DWG path in the message.",
                hint="Include both PDF and DXF/DWG paths, or pass --pdf and --drawing explicitly.",
                timings=metrics.timings_dict(),
                counters=metrics.counters_dict(),
            ))
            return exit_code_for(PIPELINE_FAILED)
    else:
        pdf, drawing, prompt = args.pdf, args.drawing, args.prompt
    if not pdf or not drawing:
        _emit(error_payload(
            PIPELINE_FAILED,
            "Provide --pdf and --drawing, or --raw with both paths in the message.",
            timings=metrics.timings_dict(),
            counters=metrics.counters_dict(),
        ))
        return exit_code_for(PIPELINE_FAILED)

    # Step 4-6: Preflight inputs & converter BEFORE importing heavy CAD modules.
    preflight = run_preflight(
        pdf,
        drawing,
        base_dir=args.base_dir,
        config_path=args.config,
        check_converter=True,
        metrics=metrics,
    )
    if not preflight["ok"]:
        _emit(preflight)
        return exit_code_for(preflight["error_code"])

    # Step 7-9: Execute pipeline and return structured summary.
    try:
        from request_pipeline import process_request

        summary = process_request(
            preflight["pdf"]["path"],
            preflight["drawing"]["path"],
            prompt,
            args.member,
            args.config,
            base_dir=args.base_dir,
            metrics=metrics,
            preflight_result=preflight,
        )
        _emit(summary)
        return 0 if summary["ok"] else 1
    except PipelineError as exc:
        _emit(exc.to_dict(timings=metrics.timings_dict(), counters=metrics.counters_dict()))
        return exit_code_for(exc.code)
    except Exception as exc:
        _emit(error_payload(
            PIPELINE_FAILED,
            str(exc),
            timings=metrics.timings_dict(),
            counters=metrics.counters_dict(),
        ))
        return 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="python -m rebar_detailer",
        description="Cross-platform CLI for opencode-rebar-detailer.",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", aliases=["env"], help="Check OS, shell, .venv, Python, deps, and external tools.")
    p_doc.add_argument("--project-root", default=None)
    p_doc.add_argument("--allow-system-python", action="store_true", default=None)
    p_doc.set_defaults(func=_cmd_doctor)

    p_res = sub.add_parser("resolve", help="Parse raw message into PDF/drawing paths and prompt.")
    p_res.add_argument("--raw", required=True)
    p_res.add_argument("--base-dir", default=None)
    p_res.set_defaults(func=_cmd_resolve)

    p_pre = sub.add_parser("preflight", help="Validate PDF, drawing format, config.md, and converter.")
    p_pre.add_argument("--raw", default=None)
    p_pre.add_argument("--pdf", default=None)
    p_pre.add_argument("--drawing", default=None)
    p_pre.add_argument("--base-dir", default=None)
    p_pre.add_argument("--config", default=None)
    p_pre.add_argument("--skip-converter-check", action="store_true")
    p_pre.set_defaults(func=_cmd_preflight)

    p_lay = sub.add_parser("layers", help="Print active layer config and build_template flag.")
    p_lay.add_argument("--config", default=None)
    p_lay.set_defaults(func=_cmd_layers)

    p_ext = sub.add_parser("extract", help="Extract schedule rows from a PDF.")
    p_ext.add_argument("pdf")
    p_ext.add_argument("--base-dir", default=None)
    p_ext.set_defaults(func=_cmd_extract)

    p_cvt = sub.add_parser("convert", help="Convert DWG <-> DXF via ODA File Converter.")
    p_cvt.add_argument("input")
    p_cvt.add_argument("--output", required=True)
    p_cvt.add_argument("--to-dwg", action="store_true")
    p_cvt.add_argument("--version", default=None)
    p_cvt.set_defaults(func=_cmd_convert)

    p_run = sub.add_parser("run", help="Run bootstrap, preflight, and full reinforcement detail pipeline.")
    p_run.add_argument("--raw", default=None)
    p_run.add_argument("--pdf", default=None)
    p_run.add_argument("--drawing", default=None)
    p_run.add_argument("--prompt", default="")
    p_run.add_argument("--member", default=None)
    p_run.add_argument("--config", default=None)
    p_run.add_argument("--base-dir", default=None)
    p_run.add_argument("--skip-env-check", action="store_true")
    p_run.add_argument("--allow-system-python", action="store_true", default=None)
    p_run.set_defaults(func=_cmd_run)

    return ap


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except PipelineError as exc:
        _emit(exc.to_dict())
        return exit_code_for(exc.code)
    except Exception as exc:
        _emit(error_payload(PIPELINE_FAILED, str(exc)))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
