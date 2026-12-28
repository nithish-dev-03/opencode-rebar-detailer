#!/usr/bin/env python3
"""Handle one user request: PDF + existing DXF/DWG + natural-language prompt.

A pre-build readiness check always runs first. When ``build_template`` is false
in ``config.md`` (default), no drawing is edited and a detailed manual drawing
brief is generated instead. When ``build_template`` is true and every required
value is available, only the requested member's ``REBAR_DETAIL_<member>``
template block definition is created/replaced in place (DWG is round-tripped
through DXF and written back over the same file); no block reference/INSERT is
created or moved and modelspace entities are left untouched. Missing required
data blocks template creation and is reported explicitly. A backup of the
original drawing is kept under .tmp/backups/ only in template-build mode. No
new DXF/DWG deliverable is created.

Usage:
    python3 request_pipeline.py --pdf <pdf> --drawing <dxf-or-dwg> --prompt "<request>"
    python3 request_pipeline.py --raw '"<pdf>" "<drawing>" create detailed reinforcement template for F1'
"""
import argparse
import json
import math
import platform
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import ezdxf  # noqa: E402

from convert_dwg import detect_cad_content_format, dwg_to_dxf, dxf_to_dwg  # noqa: E402
from detail_readiness import assess_readiness, save_manual_brief  # noqa: E402
from env_bootstrap import inspect_environment  # noqa: E402
from errors import (  # noqa: E402
    INVALID_DWG_DXF,
    PIPELINE_FAILED,
    PipelineError,
    error_payload,
    exit_code_for,
)
from extract_inputs import (  # noqa: E402
    extract_pdf, is_none_token, parse_bar_spec, parse_bbs_rows, parse_footing_schedule, safe_json,
)
from input_preflight import run_preflight  # noqa: E402
from layer_config import build_template_enabled, load_layer_config  # noqa: E402
from repair_structural_dxf import repair  # noqa: E402
from resolve_request import resolve  # noqa: E402
from telemetry import RunMetrics  # noqa: E402
from update_existing_reinforcement import (  # noqa: E402
    find_column_rect,
    find_level_info,
    find_member_geometry,
    member_id_from_prompt,
    norm_id,
    update_drawing,
)


# --------------------------------------------------------------------------
# Extract member schedule from the PDF
# --------------------------------------------------------------------------
def parse_cover(prompt, text):
    m = re.search(r"cover\s*[=:]?\s*(\d+(?:\.\d+)?)\s*mm", prompt or "", re.I)
    if m:
        return float(m.group(1)), "user prompt", False
    m = re.search(
        r"(?:footing|foundation)[^.\n]{0,80}?cover[^.\d\n]{0,20}(\d{1,3})\s*mm",
        text or "", re.I,
    )
    if m:
        return float(m.group(1)), "PDF", False
    return None, "not found in user prompt or PDF", False


def _positive_match(text, pattern):
    """True if pattern matches and is not locally negated (no/without/omit/skip/do not)."""
    for m in re.finditer(pattern, text):
        pre = text[max(0, m.start() - 30):m.start()]
        if re.search(r"\b(?:no|not|without|omit|skip|exclude|hide|avoid|do\s+not|don'?t)\b[^.,;]{0,16}$", pre):
            continue
        return True
    return False


def parse_prompt_options(prompt):
    """Decide which optional extras the user explicitly asked for.

    Default detail = diagram + dimensions only (no BBS table, subtitle, notes or
    verbose wording). Extras are enabled only by explicit positive keywords.
    """
    low = str(prompt or "").lower()
    include_bbs = _positive_match(
        low, r"\b(?:bbs|bar\s*bending\s*schedule|bending\s+schedule|bar\s+schedule)\b")
    include_notes = (
        _positive_match(low, r"\b(?:notes?|assumptions?|remarks?|comments?|wordings?|verbose|explain|explanation|subtitle)\b")
        or _positive_match(
            low,
            r"\b(?:include|add|with|show|put|write)\b[^.,;]{0,50}\b(?:text|wordings?|notes?|assumptions?|subtitle|descriptions?)\b",
        )
    )
    include_section = not _positive_match(
        low, r"\b(?:plan\s+only|no\s+section|without\s+section|omit\s+section|section\s+only\s+no)\b")
    return {
        "include_bbs": include_bbs,
        "include_notes": include_notes,
        "include_section": include_section,
    }


def parse_tof_prompt(prompt):
    m = re.search(r"(T\.?O\.?F\.?\s*[:=]?\s*-?\d+(?:\.\d+)?\s*m?)", prompt or "", re.I)
    if not m:
        return None
    return " ".join(m.group(1).split())


def _make_bar(bar, role, direction, span, dist, cover, thickness, tag, layer_offset=0.0):
    """Build one scheduled bar with clear span + two U-bar legs (reference BBS convention).

    Missing inputs are preserved as ``None`` and never replaced by invented
    defaults; derived values are only calculated when the source data is complete.
    """
    if not bar:
        return None
    dia = bar.get("dia_mm")
    spacing = bar.get("spacing_mm")
    out = {
        "mark": tag, "tag": tag, "role": role, "direction": direction,
        "dia_mm": float(dia) if dia is not None else None,
        "spacing_mm": float(spacing) if spacing is not None else None,
        "count": None,
        "clear_span_mm": None, "leg_mm": None,
        "cut_length_mm": None,
        "weight_kg": None,
        "kg_per_m": None,
    }
    if out["dia_mm"] is None or out["spacing_mm"] is None:
        return out
    if cover is None or thickness is None or span is None or dist is None:
        return out
    spacing = out["spacing_mm"]
    usable = float(dist) - 2.0 * float(cover)
    count = max(2, int(math.floor(usable / spacing + 1e-6)) + 1)
    clear = max(100.0, float(span) - 2.0 * float(cover))
    leg = max(100.0, float(thickness) - 2.0 * float(cover) - layer_offset)
    cut = clear + 2.0 * leg
    kgm = round(out["dia_mm"] * out["dia_mm"] / 162.2, 3)   # BS 8666 unit mass for T12 = 0.888 kg/m
    out.update({
        "count": count,
        "clear_span_mm": round(clear, 1),
        "leg_mm": round(leg, 1),
        "cut_length_mm": round(cut, 1),
        "weight_kg": round(cut / 1000.0 * kgm * count, 2),
        "kg_per_m": kgm,
    })
    return out


def build_spec(pdf_path, prompt, member, *, metrics=None):
    pdf_path = Path(pdf_path).resolve()
    if metrics is not None:
        with metrics.measure("document_extraction_s"):
            info = extract_pdf(pdf_path, metrics=metrics)
    else:
        info = extract_pdf(pdf_path)
    text = info.get("text", "")
    if info.get("error_code") and not text.strip():
        raise PipelineError(
            info["error_code"],
            info.get("error") or f"Could not extract text from PDF: {pdf_path.name}",
            hint="Verify the PDF contains selectable text (not corrupted or image-only).",
            details={"pdf": str(pdf_path), "method": info.get("method")},
        )
    rows = parse_footing_schedule(text)
    wanted = norm_id(member)
    row = next((r for r in rows if norm_id(r["member"]) == wanted), None)
    if row is None:
        available = sorted({r["member"] for r in rows})
        raise PipelineError(
            PIPELINE_FAILED,
            f"No footing schedule row for '{member}' was found in {pdf_path.name}. "
            f"Foundation schedule marks detected: {available or 'none'}.",
            hint="Confirm the requested member mark exists in the PDF Foundation Schedule.",
            details={"detected_members": available},
        )
    cover, cover_source, cover_assumed = parse_cover(prompt, text)
    W, L, T = float(row["width_mm"]), float(row["length_mm"]), float(row["thickness_mm"])
    options = parse_prompt_options(prompt)

    # Schedule columns: BOTTOM RFT LONG / SHORT, TOP RFT LONG / SHORT.
    # LONG bars run along the length (Y), SHORT bars run along the width (X).
    # Secondary mats sit above/below the primary mat by ~1.25 dia (reference: 250 -> 235 for T12).
    b_long = row.get("bottom_long")
    b_short = row.get("bottom_short")
    t_long = row.get("top_long")
    t_short = row.get("top_short")
    off_b_short = 1.25 * float(b_short["dia_mm"]) if (b_long and b_short and b_short.get("dia_mm")) else 0.0
    off_t_short = 1.25 * float(t_short["dia_mm"]) if (t_long and t_short and t_short.get("dia_mm")) else 0.0
    cover_for_calc = cover if cover is not None else None
    bottom_long = _make_bar(b_long, "bottom", "y", L, W, cover_for_calc, T, "B1", 0.0)
    bottom_short = _make_bar(b_short, "bottom", "x", W, L, cover_for_calc, T, "B2", off_b_short)
    top_long = _make_bar(t_long, "top", "y", L, W, cover_for_calc, T, "T1", 0.0)
    top_short = _make_bar(t_short, "top", "x", W, L, cover_for_calc, T, "T2", off_t_short)

    raw_schedule = {
        "bottom_long": row.get("bottom_long_token"),
        "bottom_short": row.get("bottom_short_token"),
        "top_long": row.get("top_long_token"),
        "top_short": row.get("top_short_token"),
    }
    bars = [b for b in (bottom_long, bottom_short, top_long, top_short) if b]
    # Attach real BBS bar marks from the PDF when present (never guess mark numbers).
    bbs_pdf_rows = parse_bbs_rows(text, wanted)
    if bbs_pdf_rows:
        for bar in bars:
            if bar.get("cut_length_mm") is None:
                continue
            for r in bbs_pdf_rows:
                if (int(round(float(r["dia_mm"]))) == int(round(bar["dia_mm"]))
                        and abs(float(r["length_mm"]) - float(bar["cut_length_mm"])) <= max(5.0, 0.02 * bar["cut_length_mm"])):
                    bar["bbs_mark"] = str(r["mark"])
                    bar["mark"] = str(r["mark"])
                    bar["bbs_source"] = "PDF BBS"
                    break

    bbs = []
    for bar in bars:
        if bar.get("cut_length_mm") is None or bar.get("count") is None:
            continue
        bbs.append({
            "mark": bar.get("bbs_mark") or bar["tag"],
            "dia_mm": bar["dia_mm"],
            "length_mm": bar["cut_length_mm"],
            "cut_length_mm": bar["cut_length_mm"],
            "count": bar["count"],
            "qty": bar["count"],
            "kg_per_m": bar["kg_per_m"],
            "weight_kg": bar["weight_kg"],
            "clear_span_mm": bar["clear_span_mm"],
            "leg_mm": bar["leg_mm"],
            "shape_text": f"U {bar['clear_span_mm']:.0f}+2x{bar['leg_mm']:.0f}",
        })

    assumptions = []
    if cover is not None:
        assumptions.append(f"Cover {cover:.0f} mm from {cover_source}.")
    assumptions.append(
        "Bar shape = clear span + 2 x U-legs (legs = footing thickness - 2 x cover; secondary mat reduced by 1.25 dia), matching the reference BBS; verify before fabrication."
    )
    assumptions.append("Bar counts = floor((distribution span - 2 x cover) / spacing) + 1; spacing assumed to start at cover.")
    top_tokens = (raw_schedule["top_long"], raw_schedule["top_short"])
    if all(is_none_token(tok) for tok in top_tokens):
        assumptions.append("Top reinforcement is marked as none/not applicable in the schedule row.")
    if not bbs_pdf_rows:
        assumptions.append(
            "Bar mark numbers are not present in the supplied PDF; callouts show position tags (B1/B2) without BBS mark numbers."
        )

    spec = {
        "id": wanted,
        "member": wanted,
        "geometry": {"width_mm": W, "length_mm": L, "thickness_mm": T},
        "cover_mm": cover,
        "cover_source": cover_source,
        "cover_assumed": cover_assumed,
        "raw_schedule": raw_schedule,
        "bottom_long": bottom_long,
        "bottom_short": bottom_short,
        "top_long": top_long,
        "top_short": top_short,
        "bbs": bbs,
        "assumptions": assumptions,
        "notes": [
            f"Source PDF: {pdf_path.name}; Foundation Schedule row {wanted}: "
            f"{W:.0f} x {L:.0f} x {T:.0f} mm.",
            f"Request: {prompt}" if prompt else "",
        ],
        "options": options,
        "tof_prompt": parse_tof_prompt(prompt),
        "pdf": str(pdf_path),
        "pages": info.get("pages"),
        "user_note": prompt,
    }
    spec["notes"] = [n for n in spec["notes"] if n]
    return spec


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------
def _backup_original(path):
    backup_dir = PROJECT_ROOT / ".tmp" / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / f"{path.stem}-original-{datetime.now().strftime('%Y%m%d-%H%M%S')}{path.suffix}"
    shutil.copy2(path, backup)
    return backup


def _verify_dxf(path, block_name):
    doc = ezdxf.readfile(str(path))
    msp = doc.modelspace()
    template_block = doc.blocks.get(block_name) if block_name in doc.blocks else None
    template_entity_count = len(template_block) if template_block is not None else 0
    block_layers = []
    if template_block is not None:
        block_layers = sorted({
            str(e.dxf.get("layer", "")) for e in template_block
            if e.dxf.get("layer")
        })
    auditor = doc.audit()
    return {
        "readable": True,
        "modelspace_entities": len(msp),
        "template_present": template_entity_count > 0,
        "template_entity_count": template_entity_count,
        "block_entity_layers": block_layers,
        "layer_count": len(doc.layers),
        "audit_errors": len(auditor.errors),
    }


def _assert_not_native_dwg(path):
    """Safety invariant: never pass native DWG content directly to ezdxf."""
    fmt = detect_cad_content_format(path)
    if fmt["format"] == "dwg":
        raise PipelineError(
            INVALID_DWG_DXF,
            f"Refusing to pass native DWG file '{path}' directly to ezdxf.",
            hint="Convert DWG to DXF using ODA File Converter first.",
            details={"detected_format": fmt["format"], "header": fmt.get("header")},
        )


def _prepare_working_dxf(drawing, work, is_dwg, *, metrics=None):
    """Return (readable_dxf_path, conv_in_or_None, repaired_input)."""
    if is_dwg:
        working_dxf = work / "source.dxf"
        conv_in = dwg_to_dxf(drawing, working_dxf, metrics=metrics)
        readable = working_dxf
        repaired = False
        _assert_not_native_dwg(readable)
        try:
            ezdxf.readfile(str(readable))
        except Exception:
            repaired_path = work / "source_repaired.dxf"
            repair(str(readable), repaired_path, work / "repair_report.json")
            readable = repaired_path
            repaired = True
        return readable, conv_in, repaired
    readable = drawing
    _assert_not_native_dwg(readable)
    repaired = False
    try:
        ezdxf.readfile(str(readable))
    except Exception:
        repaired_path = work / "source_repaired.dxf"
        repair(str(readable), repaired_path, work / "repair_report.json")
        readable = repaired_path
        repaired = True
    return readable, None, repaired


def _inspect_drawing_path(readable, member, spec):
    """Read-only inspection of drawing data needed for template/readiness checks."""
    info = {
        "inspection_ok": False,
        "footing_found": False,
        "found_label": None,
        "label_layer": None,
        "label_height": None,
        "footing_rect": None,
        "footing_layer": None,
        "footing_source": None,
        "drawing_scale": None,
        "footing_error": None,
        "column": None,
        "column_rect_on_drawing": None,
        "level_info": {"tof": None, "thickness_note": None, "source": None},
        "errors": [],
    }
    try:
        doc = ezdxf.readfile(str(readable))
        msp = doc.modelspace()
    except Exception as exc:
        msg = f"Could not read drawing for inspection: {exc}"
        info["errors"].append(msg)
        info["footing_error"] = msg
        return info
    info["inspection_ok"] = True

    geo = spec.get("geometry") or {}
    W, L = geo.get("width_mm"), geo.get("length_mm")
    dims = (float(W), float(L)) if (W and L) else None
    found = None
    try:
        found = find_member_geometry(msp, member, dims)
    except Exception as exc:
        info["footing_error"] = str(exc)

    if found:
        rect = found["rect"]
        info.update({
            "footing_found": True,
            "found_label": found.get("text"),
            "label_layer": found.get("label_layer"),
            "label_height": round(float(found.get("label_height") or 0.0), 3),
            "footing_rect": [round(float(v), 2) for v in rect],
            "footing_layer": found.get("layer"),
            "footing_source": found.get("rect_source"),
        })
        if dims and W and L:
            fx = float(rect[2]) - float(rect[0])
            fy = float(rect[3]) - float(rect[1])
            if fx > 0 and fy > 0:
                scale_w = fx / float(W)
                scale_h = fy / float(L)
                info["drawing_scale"] = round((scale_w + scale_h) / 2.0, 6)
                try:
                    col_model = find_column_rect(msp, rect)
                except Exception as exc:
                    col_model = None
                    info["errors"].append(f"Column inspection failed: {exc}")
                if col_model:
                    info["column_rect_on_drawing"] = [round(float(v), 2) for v in col_model]
                    info["column"] = {
                        "source": "existing drawing column outline inside footing",
                        "rect_on_drawing": info["column_rect_on_drawing"],
                        "width_mm": round((float(col_model[2]) - float(col_model[0])) / fx * float(W), 2),
                        "length_mm": round((float(col_model[3]) - float(col_model[1])) / fy * float(L), 2),
                        "offset_from_left_mm": round((float(col_model[0]) - float(rect[0])) / fx * float(W), 2),
                        "offset_from_bottom_mm": round((float(col_model[1]) - float(rect[1])) / fy * float(L), 2),
                    }

    try:
        info["level_info"] = find_level_info(msp, member, spec)
    except Exception as exc:
        info["errors"].append(f"Level inspection failed: {exc}")
    return info


def _base_summary_fields(pdf, drawing, config_file, spec, readiness):
    return {
        "member": spec["member"],
        "pdf": str(pdf),
        "drawing": str(drawing),
        "config": str(config_file),
        "geometry_mm": spec["geometry"],
        "cover_mm": spec.get("cover_mm"),
        "cover_source": spec.get("cover_source"),
        "cover_assumed": spec.get("cover_assumed", False),
        "detail_options": spec.get("options"),
        "ready_to_build_template": readiness["ready_to_build_template"],
        "ready_to_draw_manually": readiness["ready_to_draw_manually"],
        "missing_data": readiness["missing_data"],
        "missing_required_for_template": readiness["missing_required_for_template"],
        "missing_required_for_manual_drawing": readiness["missing_required_for_manual_drawing"],
        "optional_missing": readiness["optional_missing"],
        "readiness_items": readiness["items"],
        "assumptions": spec["assumptions"],
    }


def process_request(
    pdf,
    drawing,
    prompt,
    member=None,
    config_path=None,
    *,
    base_dir=None,
    metrics=None,
    preflight_result=None,
):
    run_metrics = metrics or RunMetrics()
    total_start = time.perf_counter()

    def _finalize_metrics():
        run_metrics.add_duration("total_pipeline_s", time.perf_counter() - total_start)
        return run_metrics.timings_dict(), run_metrics.counters_dict()

    preflight = preflight_result if preflight_result is not None else run_preflight(
        pdf,
        drawing,
        base_dir=base_dir,
        config_path=config_path,
        check_converter=True,
        metrics=run_metrics,
    )
    if not preflight["ok"]:
        timings, counters = _finalize_metrics()
        raise PipelineError(
            preflight["error_code"] or PIPELINE_FAILED,
            preflight["message"],
            hint=preflight.get("hint"),
            details={
                "preflight": {
                    "pdf_ok": preflight["pdf"]["ok"],
                    "drawing_ok": preflight["drawing"]["ok"],
                    "detected_format": preflight["drawing"].get("detected_format"),
                },
                "timings": timings,
                "counters": counters,
            },
        )

    pdf = Path(preflight["pdf"]["path"])
    drawing = Path(preflight["drawing"]["path"])
    is_dwg = bool(preflight["drawing"].get("is_dwg"))
    preflight_meta = {
        "pdf_ok": preflight["pdf"]["ok"],
        "drawing_ok": preflight["drawing"]["ok"],
        "detected_format": preflight["drawing"].get("detected_format"),
        "dwg_version": preflight["drawing"].get("dwg_version"),
        "is_dwg": is_dwg,
        "converter_checked": preflight.get("converter") is not None,
        "converter_ok": bool(preflight["converter"]["ok"]) if preflight.get("converter") else None,
    }

    member = norm_id(member or member_id_from_prompt(prompt) or "")
    if not member:
        raise PipelineError(
            PIPELINE_FAILED,
            "Could not identify the member in the prompt. Mention a member such as F1, F2, F3...",
            hint="Include a footing/member identifier (e.g. F1, F2, F3) in the prompt or pass --member.",
        )

    # Read config first: both layer standard and build_template flag come from config.md.
    layer_config, config_file = load_layer_config(config_path)
    build_template = build_template_enabled(layer_config)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    work = PROJECT_ROOT / ".tmp" / "requests" / f"{drawing.stem}-{member}-{stamp}"
    work.mkdir(parents=True, exist_ok=True)
    spec = build_spec(pdf, prompt, member, metrics=run_metrics)
    (work / "spec.json").write_text(safe_json(spec), encoding="utf-8")

    readable, conv_in, repaired = _prepare_working_dxf(drawing, work, is_dwg, metrics=run_metrics)
    with run_metrics.measure("drawing_inspection_s"):
        drawing_info = _inspect_drawing_path(readable, member, spec)
    (work / "drawing_inspection.json").write_text(safe_json(drawing_info), encoding="utf-8")

    readiness = assess_readiness(spec, drawing_info)
    (work / "readiness.json").write_text(safe_json(readiness), encoding="utf-8")
    base = _base_summary_fields(pdf, drawing, config_file, spec, readiness)
    warnings = []
    plat_info = {"system": platform.system(), "release": platform.release(), "machine": platform.machine()}

    # ---------------- Manual drawing brief mode (default when flag is false) ----------------
    if not build_template:
        brief, _md = save_manual_brief(
            work, member, spec, readiness, drawing_info, layer_config, pdf, drawing
        )
        timings, counters = _finalize_metrics()
        summary = {
            "ok": True,
            "error_code": None,
            "status": "manual_brief_generated",
            "mode": "manual_brief",
            "build_template": False,
            "drawing_modified": False,
            "template_built": False,
            "platform": plat_info,
            "preflight": preflight_meta,
            "drawing_inspection": drawing_info,
            "manual_brief_path": str(work / "manual_brief.md"),
            "manual_brief_json": str(work / "manual_brief.json"),
            "manual_brief": brief,
            "warnings": warnings,
            "timings": timings,
            "counters": counters,
            "work_dir": str(work),
            **base,
        }
        (work / "summary.json").write_text(
            safe_json({"summary": summary, "readiness": readiness, "drawing_inspection": drawing_info}),
            encoding="utf-8",
        )
        return summary

    # ---------------- Template build mode: stop before editing if data is missing ----------------
    if not readiness["ready_to_build_template"]:
        missing_labels = [i["label"] for i in readiness["missing_required_for_template"]]
        timings, counters = _finalize_metrics()
        summary = {
            "ok": False,
            "error_code": None,
            "status": "blocked_missing_data",
            "mode": "template_build",
            "build_template": True,
            "drawing_modified": False,
            "template_built": False,
            "platform": plat_info,
            "preflight": preflight_meta,
            "message": (
                "Template creation was stopped before editing the drawing. Missing required data: "
                + "; ".join(missing_labels)
            ),
            "drawing_inspection": drawing_info,
            "warnings": warnings,
            "timings": timings,
            "counters": counters,
            "work_dir": str(work),
            **base,
        }
        (work / "summary.json").write_text(
            safe_json({"summary": summary, "readiness": readiness, "drawing_inspection": drawing_info}),
            encoding="utf-8",
        )
        return summary

    original_backup = _backup_original(drawing)

    if is_dwg:
        update_report = update_drawing(readable, member, spec, work / "update_report.json", config_path)
        if not update_report.get("template_present_after_reload"):
            raise PipelineError(PIPELINE_FAILED, "Detail template block was not found after saving the working DXF.")
        block_name = update_report["block"]
        # Write the edited DXF back over the original DWG.
        conv_out = dxf_to_dwg(readable, drawing, version=conv_in.get("version"), metrics=run_metrics)
        # Verify the DWG round trip by converting it once more and reopening.
        verify_dxf = work / "verify.dxf"
        conv_verify = dwg_to_dxf(drawing, verify_dxf, metrics=run_metrics)
        _assert_not_native_dwg(verify_dxf)
        verified = _verify_dxf(verify_dxf, block_name)
        if not verified.get("template_present"):
            shutil.copy2(original_backup, drawing)
            raise PipelineError(
                PIPELINE_FAILED,
                "DWG verification failed (detail template block missing after round trip); original DWG was restored from backup.",
            )
        if verified.get("modelspace_entities") != update_report.get("modelspace_entities_after"):
            warnings.append(
                "DWG round-trip entity count differs: edited DXF "
                f"{update_report.get('modelspace_entities_after')} vs verified DWG {verified.get('modelspace_entities')}"
            )
        if verified.get("template_entity_count") != update_report.get("template_entity_count"):
            warnings.append(
                "DWG round-trip template entity count differs: edited DXF "
                f"{update_report.get('template_entity_count')} vs verified DWG {verified.get('template_entity_count')}"
            )
        if verified.get("modelspace_entities") == 0:
            warnings.append("Verified DWG has an empty model space; review before using.")
        report = {
            "drawing": str(drawing),
            "drawing_format": "dwg",
            "conversion_in": conv_in,
            "conversion_out": conv_out,
            "conversion_verify": conv_verify,
            "repaired_input": repaired,
            "update": update_report,
            "verification": verified,
            "original_backup": str(original_backup),
        }
    else:
        update_report = update_drawing(readable, member, spec, work / "update_report.json", config_path)
        if repaired:
            shutil.copy2(readable, drawing)
        block_name = update_report["block"]
        _assert_not_native_dwg(drawing)
        verified = _verify_dxf(drawing, block_name)
        if not verified.get("template_present"):
            shutil.copy2(original_backup, drawing)
            raise PipelineError(
                PIPELINE_FAILED,
                "Saved DXF verification failed (detail template block missing); original DXF was restored.",
            )
        report = {
            "drawing": str(drawing),
            "drawing_format": "dxf",
            "repaired_input": repaired,
            "update": update_report,
            "verification": verified,
            "original_backup": str(original_backup),
        }

    ok = bool(
        readiness["ready_to_build_template"]
        and report["update"].get("layer_config")
        and report["update"].get("template_present_after_reload")
        and report["update"].get("audit_errors", 0) == 0
        and not report["update"].get("added_handles")
        and not report["update"].get("removed_handles")
        and report["verification"].get("template_present")
        and report["verification"].get("audit_errors", 0) == 0
    )
    timings, counters = _finalize_metrics()
    summary = {
        "ok": ok,
        "error_code": None if ok else PIPELINE_FAILED,
        "status": "template_built" if ok else "template_verification_failed",
        "mode": "template_build",
        "build_template": True,
        "drawing_modified": True,
        "template_built": bool(update_report.get("template_present_after_reload")),
        "platform": plat_info,
        "preflight": preflight_meta,
        "original_backup": str(original_backup),
        "column_source": report["update"].get("column_source"),
        "level_info": report["update"].get("level_info"),
        "bars": {
            k: {kk: spec[k][kk] for kk in ("mark", "dia_mm", "spacing_mm", "count", "cut_length_mm", "weight_kg", "direction")}
            for k in ("bottom_long", "bottom_short", "top_long", "top_short") if spec.get(k)
        },
        "template_block": report["update"]["block"],
        "template_only": True,
        "template_present_after_reload": report["update"].get("template_present_after_reload"),
        "template_entity_count": report["update"].get("template_entity_count"),
        "footing_rect": report["update"]["footing_rect"],
        "footing_layer": report["update"]["footing_layer"],
        "drawing_scale": report["update"]["drawing_scale"],
        "unchanged_entities": report["update"]["unchanged_entities"],
        "added_handles": report["update"]["added_handles"],
        "removed_handles": report["update"]["removed_handles"],
        "modelspace_entities_after": report["update"]["modelspace_entities_after"],
        "audit_errors": report["update"]["audit_errors"],
        "layer_config": report["update"].get("layer_config"),
        "layer_mapping": report["update"].get("layer_mapping", {}),
        "layers_used": report["update"].get("layers_used", []),
        "layers_created": report["update"].get("layers_created", []),
        "layers_removed": report["update"].get("layers_removed", []),
        "layer_warnings": report["update"].get("layer_warnings", []),
        "block_entity_layers_verified": report["verification"].get("block_entity_layers", []),
        "warnings": warnings,
        "timings": timings,
        "counters": counters,
        "work_dir": str(work),
        **base,
    }
    (work / "summary.json").write_text(
        safe_json({"summary": summary, "readiness": readiness, "drawing_inspection": drawing_info} | report),
        encoding="utf-8",
    )
    return summary


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--raw", default=None, help="Raw user message containing the PDF path, drawing path and prompt")
    ap.add_argument("--pdf", default=None)
    ap.add_argument("--drawing", default=None)
    ap.add_argument("--prompt", default="")
    ap.add_argument("--member", default=None)
    ap.add_argument("--config", default=None, help="Path to layer config.md (default: project config.md)")
    ap.add_argument("--base-dir", default=None, help="Base directory for relative input paths (default: cwd)")
    ap.add_argument("--skip-env-check", action="store_true", help="Skip env_bootstrap check (used when already verified)")
    args = ap.parse_args()

    run_metrics = RunMetrics()
    try:
        if not args.skip_env_check:
            env_report = inspect_environment(metrics=run_metrics)
            if not env_report["ok"]:
                print(json.dumps(env_report, indent=2))
                raise SystemExit(exit_code_for(env_report["error_code"]))

        if args.raw:
            r = resolve(args.raw, base_dir=args.base_dir)
            pdf, drawing, prompt = r["pdf"], r["drawing"], r["prompt"]
            if not pdf or not drawing:
                raise PipelineError(
                    PIPELINE_FAILED,
                    "Could not find both a PDF path and a DXF/DWG path in the message.",
                    hint="Provide full or relative paths to both a .pdf schedule and a .dwg/.dxf drawing, "
                         "or use --pdf and --drawing explicitly.",
                )
        else:
            pdf, drawing, prompt = args.pdf, args.drawing, args.prompt
        if not pdf or not drawing:
            raise PipelineError(
                PIPELINE_FAILED,
                "Provide --pdf and --drawing, or --raw with both paths in the message.",
            )

        summary = process_request(
            pdf,
            drawing,
            prompt,
            args.member,
            args.config,
            base_dir=args.base_dir,
            metrics=run_metrics,
        )
        print(json.dumps(summary, indent=2))
        raise SystemExit(0 if summary["ok"] else 1)
    except PipelineError as exc:
        print(json.dumps(exc.to_dict(timings=run_metrics.timings_dict(), counters=run_metrics.counters_dict()), indent=2))
        raise SystemExit(exit_code_for(exc.code))
    except SystemExit:
        raise
    except Exception as exc:
        print(json.dumps(error_payload(
            PIPELINE_FAILED,
            str(exc),
            timings=run_metrics.timings_dict(),
            counters=run_metrics.counters_dict(),
        ), indent=2))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
