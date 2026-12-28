#!/usr/bin/env python3
"""Handle one user request: PDF + existing DXF/DWG + natural-language prompt.

Hardened non-destructive pipeline flow:
  Input DXF/DWG -> Original SHA-256 preserved -> Non-destructive Repair/Preflight
  -> Drawing Inspection -> Scored & Ambiguity-Aware Geometry Matching
  -> Dimension Validation -> Engineering Data Extraction -> Versioned Rule Validation
  -> Traceable Reinforcement Calculations -> Pre-build Readiness Gate
  -> Manual Brief (build_template=false) OR Template Block Generation (build_template=true)
  -> Post-save Verification -> Separate Output File + Structured Reports

Original drawings are NEVER automatically overwritten. Replacing the source
drawing requires explicit ``--allow-overwrite-source`` opt-in AND a safe repair
status (never ``PARTIALLY_RECOVERED``, ``INVALID``, or ``RECOVERY_FAILED``).

Usage:
    python3 request_pipeline.py --pdf <pdf> --drawing <dxf-or-dwg> --prompt "<request>"
    python3 request_pipeline.py --raw '"<pdf>" "<drawing>" create detailed reinforcement template for F1'
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
OPENCODE_ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(OPENCODE_ROOT))

import ezdxf  # noqa: E402

from convert_dwg import dwg_to_dxf, dxf_to_dwg  # noqa: E402
from detail_readiness import assess_readiness, save_manual_brief  # noqa: E402
from dxf_repair_service import RepairStatus, compute_sha256, repair_dxf  # noqa: E402
from engineering import (  # noqa: E402
    OutputMode,
    calculate_footing_reinforcement,
    get_drafting_conventions,
    resolve_rule_set,
    validate_footing_engineering,
)
from extract_inputs import (  # noqa: E402
    extract_pdf,
    is_none_token,
    parse_bbs_rows,
    parse_footing_schedule,
    safe_json,
)
from geometry_matching_service import (  # noqa: E402
    MatchingConfig,
    MatchStatus,
    match_column_geometry,
    match_footing_geometry,
)
from layer_config import build_template_enabled, load_layer_config  # noqa: E402
from resolve_request import resolve  # noqa: E402
from update_existing_reinforcement import (  # noqa: E402
    find_level_info,
    member_id_from_prompt,
    norm_id,
    update_drawing,
)

logger = logging.getLogger("rebar_pipeline")


# --------------------------------------------------------------------------
# Prompt & PDF parsing helpers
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


def build_spec(
    pdf_path,
    prompt,
    member,
    rule_set=None,
    output_mode=OutputMode.PRELIMINARY.value,
):
    """Extract PDF schedule inputs and compute traceable reinforcement specs."""
    if rule_set is None:
        rule_set = resolve_rule_set()

    pdf_path = Path(pdf_path).resolve()
    info = extract_pdf(pdf_path)
    text = info.get("text", "")
    rows = parse_footing_schedule(text)
    wanted = norm_id(member)
    matching_rows = [r for r in rows if norm_id(r["member"]) == wanted]
    if not matching_rows:
        available = sorted({r["member"] for r in rows})
        raise RuntimeError(
            f"No footing schedule row for '{member}' was found in {pdf_path.name}. "
            f"Foundation schedule marks detected: {available or 'none'}."
        )
    row = matching_rows[0]
    conflicting_inputs = []
    if len(matching_rows) > 1:
        sigs = {
            (r["width_mm"], r["length_mm"], r["thickness_mm"], r.get("bottom_long_token"), r.get("bottom_short_token"))
            for r in matching_rows
        }
        if len(sigs) > 1:
            conflicting_inputs.append(
                f"Multiple conflicting schedule rows found for '{wanted}' in {pdf_path.name}."
            )

    cover, cover_source, cover_assumed = parse_cover(prompt, text)
    # Detect conflicting cover values if both prompt and PDF state different covers
    prompt_cover, _, _ = parse_cover(prompt, "")
    pdf_cover, _, _ = parse_cover("", text)
    if prompt_cover is not None and pdf_cover is not None and abs(prompt_cover - pdf_cover) > 1e-3:
        conflicting_inputs.append(
            f"Prompt cover ({prompt_cover:g} mm) conflicts with PDF cover ({pdf_cover:g} mm)."
        )

    W, L, T = float(row["width_mm"]), float(row["length_mm"]), float(row["thickness_mm"])
    options = parse_prompt_options(prompt)
    schedule_bars = {
        "bottom_long": row.get("bottom_long"),
        "bottom_short": row.get("bottom_short"),
        "top_long": row.get("top_long"),
        "top_short": row.get("top_short"),
    }
    raw_schedule = {
        "bottom_long": row.get("bottom_long_token"),
        "bottom_short": row.get("bottom_short_token"),
        "top_long": row.get("top_long_token"),
        "top_short": row.get("top_short_token"),
    }
    bbs_pdf_rows = parse_bbs_rows(text, wanted)

    eng_data, by_role, bbs = calculate_footing_reinforcement(
        member_id=wanted,
        width_mm=W,
        length_mm=L,
        thickness_mm=T,
        clear_cover_mm=cover,
        cover_source=cover_source,
        schedule_bars=schedule_bars,
        rule_set=rule_set,
        bbs_pdf_rows=bbs_pdf_rows,
        output_mode=output_mode,
    )
    eng_validation = validate_footing_engineering(
        eng_data,
        rule_set,
        output_mode=output_mode,
        conflicting_inputs=conflicting_inputs,
    )
    drafting_conventions = get_drafting_conventions(rule_set)

    assumptions = []
    if cover is not None:
        assumptions.append(f"Cover {cover:.0f} mm from {cover_source}.")
    assumptions.append(
        f"Calculations driven by rule set '{rule_set.rule_set_id}' v{rule_set.version} "
        f"(status: {rule_set.status})."
    )
    assumptions.append(
        "Bar shape = clear span + 2 x U-legs (legacy unapproved rule; verify before fabrication)."
    )
    top_tokens = (raw_schedule["top_long"], raw_schedule["top_short"])
    if all(is_none_token(tok) for tok in top_tokens):
        assumptions.append("Top reinforcement is marked as none/not applicable in the schedule row.")
    if not bbs_pdf_rows:
        assumptions.append(
            "Bar mark numbers are not present in the supplied PDF; callouts show position tags (B1/B2) without BBS mark numbers."
        )
    assumptions.extend(eng_validation.warnings)

    spec = {
        "id": wanted,
        "member": wanted,
        "output_mode": output_mode,
        "requires_engineer_review": eng_validation.requires_engineer_review,
        "rule_set_id": rule_set.rule_set_id,
        "rule_set_version": rule_set.version,
        "rule_set_status": rule_set.status,
        "geometry": {"width_mm": W, "length_mm": L, "thickness_mm": T},
        "cover_mm": cover,
        "cover_source": cover_source,
        "cover_assumed": cover_assumed,
        "raw_schedule": raw_schedule,
        "bottom_long": by_role["bottom_long"].to_legacy_dict() if by_role["bottom_long"] else None,
        "bottom_short": by_role["bottom_short"].to_legacy_dict() if by_role["bottom_short"] else None,
        "top_long": by_role["top_long"].to_legacy_dict() if by_role["top_long"] else None,
        "top_short": by_role["top_short"].to_legacy_dict() if by_role["top_short"] else None,
        "bbs": bbs,
        "drafting_conventions": drafting_conventions.to_dict(),
        "engineering_data": eng_data.to_dict(),
        "engineering_validation": eng_validation.to_dict(),
        "assumptions": assumptions,
        "notes": [
            f"Source PDF: {pdf_path.name}; Foundation Schedule row {wanted}: "
            f"{W:.0f} x {L:.0f} x {T:.0f} mm.",
            f"Output mode: {output_mode} (PRELIMINARY — requires qualified structural engineer review).",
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
# Pipeline helpers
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


def _prepare_working_dxf(drawing, work, is_dwg):
    """Non-destructively prepare a working DXF and run preflight/repair audit.

    Returns ``(readable_dxf_path_or_None, conv_in_or_None, repair_report)``.
    The original file is NEVER modified.
    """
    input_dir = work / "input"
    working_dir = work / "working"
    reports_dir = work / "reports"
    input_dir.mkdir(parents=True, exist_ok=True)
    working_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    if is_dwg:
        # Preserve original DWG copy before conversion
        shutil.copy2(drawing, input_dir / f"original{drawing.suffix}")
        converted_dxf = working_dir / "source_converted.dxf"
        conv_in = dwg_to_dxf(drawing, converted_dxf)
        repair_report = repair_dxf(
            input_dxf=converted_dxf,
            job_dir=work,
            report_path=reports_dir / "repair_report.json",
        )
        # Keep top-level copy for convenience
        (work / "repair_report.json").write_text(
            json.dumps(repair_report.to_dict(), indent=2, default=str), encoding="utf-8"
        )
        return (
            Path(repair_report.repaired_path) if repair_report.repaired_path else None,
            conv_in,
            repair_report,
        )

    repair_report = repair_dxf(
        input_dxf=drawing,
        job_dir=work,
        report_path=reports_dir / "repair_report.json",
    )
    (work / "repair_report.json").write_text(
        json.dumps(repair_report.to_dict(), indent=2, default=str), encoding="utf-8"
    )
    return (
        Path(repair_report.repaired_path) if repair_report.repaired_path else None,
        None,
        repair_report,
    )


def _inspect_drawing_path(readable, member, spec, matching_config=None):
    """Read-only inspection using the explainable geometry matching service."""
    info = {
        "inspection_ok": False,
        "footing_found": False,
        "found_label": None,
        "label_layer": None,
        "label_height": None,
        "footing_rect": None,
        "footing_corners": None,
        "footing_layer": None,
        "footing_source": None,
        "selected_geometry_handle": None,
        "geometry_confidence": 0.0,
        "geometry_match_status": MatchStatus.NO_MATCH.value,
        "geometry_candidate_count": 0,
        "geometry_rotation_degrees": 0.0,
        "dimension_validation": None,
        "drawing_scale": None,
        "footing_error": None,
        "geometry_match": None,
        "column": None,
        "column_rect_on_drawing": None,
        "column_match": None,
        "level_info": {"tof": None, "thickness_note": None, "source": None},
        "errors": [],
    }
    if readable is None or not Path(readable).is_file():
        msg = "No valid working DXF available for drawing inspection."
        info["errors"].append(msg)
        info["footing_error"] = msg
        return info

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
    match_res = match_footing_geometry(msp, member, expected_dims_mm=dims, config=matching_config)
    info["geometry_match"] = match_res.to_dict()
    info["geometry_match_status"] = match_res.status
    info["geometry_confidence"] = match_res.confidence
    info["geometry_candidate_count"] = match_res.candidate_count
    info["dimension_validation"] = match_res.dimension_validation
    info["geometry_rotation_degrees"] = match_res.rotation_degrees

    if match_res.status == MatchStatus.MATCHED.value and match_res.rect:
        rect = match_res.rect
        info.update({
            "footing_found": True,
            "found_label": match_res.label_text,
            "label_layer": match_res.label_layer,
            "label_height": round(float(match_res.label_height or 0.0), 3),
            "footing_rect": [round(float(v), 2) for v in rect],
            "footing_corners": match_res.corners,
            "footing_layer": match_res.layer,
            "footing_source": match_res.geometry_type,
            "selected_geometry_handle": match_res.selected_entity_handle,
        })
        if dims and W and L:
            fx = float(rect[2]) - float(rect[0])
            fy = float(rect[3]) - float(rect[1])
            scale_est = match_res.scale_estimate or ((fx / float(W) + fy / float(L)) / 2.0)
            if scale_est and scale_est > 0:
                info["drawing_scale"] = round(float(scale_est), 6)
                col_res = match_column_geometry(
                    msp, rect, footing_corners=match_res.corners, config=matching_config
                )
                info["column_match"] = col_res.to_dict()
                if col_res.status == MatchStatus.AMBIGUOUS.value:
                    info["errors"].append("Multiple distinct column outlines found inside footing footprint.")
                elif col_res.status == MatchStatus.MATCHED.value and col_res.rect:
                    col_model = col_res.rect
                    info["column_rect_on_drawing"] = [round(float(v), 2) for v in col_model]
                    info["column"] = {
                        "source": "existing drawing column outline inside footing",
                        "entity_handle": col_res.selected_entity_handle,
                        "geometry_type": col_res.geometry_type,
                        "rotation_degrees": col_res.rotation_degrees,
                        "rect_on_drawing": info["column_rect_on_drawing"],
                        "width_mm": round((float(col_model[2]) - float(col_model[0])) / fx * float(W), 2),
                        "length_mm": round((float(col_model[3]) - float(col_model[1])) / fy * float(L), 2),
                        "offset_from_left_mm": round((float(col_model[0]) - float(rect[0])) / fx * float(W), 2),
                        "offset_from_bottom_mm": round((float(col_model[1]) - float(rect[1])) / fy * float(L), 2),
                    }
    else:
        reason = "; ".join(match_res.warnings) if match_res.warnings else match_res.status
        info["footing_error"] = f"Geometry matching status={match_res.status}: {reason}"

    try:
        info["level_info"] = find_level_info(msp, member, spec)
    except Exception as exc:
        info["errors"].append(f"Level inspection failed: {exc}")
    return info


def _base_summary_fields(pdf, drawing, config_file, spec, readiness, repair_report, drawing_info, original_sha256):
    eng_val = spec.get("engineering_validation") or {}
    return {
        "member": spec["member"],
        "pdf": str(pdf),
        "drawing": str(drawing),
        "config": str(config_file),
        "original_sha256": original_sha256,
        "original_modified": False,
        "repair_status": repair_report.status,
        "preservation_status": repair_report.preservation.to_dict(),
        "repair_report_path": repair_report.report_path,
        "selected_geometry_handle": drawing_info.get("selected_geometry_handle"),
        "geometry_confidence": drawing_info.get("geometry_confidence"),
        "geometry_match_status": drawing_info.get("geometry_match_status"),
        "geometry_candidate_count": drawing_info.get("geometry_candidate_count"),
        "dimension_validation": drawing_info.get("dimension_validation"),
        "geometry_match": drawing_info.get("geometry_match"),
        "rule_set_id": spec.get("rule_set_id"),
        "rule_set_version": spec.get("rule_set_version"),
        "rule_set_status": spec.get("rule_set_status"),
        "output_mode": spec.get("output_mode"),
        "missing_engineering_inputs": eng_val.get("missing_inputs", []),
        "calculation_status": "COMPLETE" if not eng_val.get("missing_inputs") else "INCOMPLETE",
        "engineering_validation": eng_val,
        "requires_engineer_review": bool(
            spec.get("requires_engineer_review", True)
            or repair_report.requires_engineer_review
            or repair_report.status != RepairStatus.VALID.value
        ),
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


def _write_summary(work, payload):
    text = safe_json(payload)
    (work / "summary.json").write_text(text, encoding="utf-8")
    reports_dir = work / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "summary.json").write_text(text, encoding="utf-8")


def process_request(
    pdf,
    drawing,
    prompt,
    member=None,
    config_path=None,
    output_path=None,
    output_mode=OutputMode.PRELIMINARY.value,
    rules_path=None,
    rule_version=None,
    allow_overwrite_source=False,
    matching_config=None,
):
    pdf = Path(pdf).expanduser().resolve()
    drawing = Path(drawing).expanduser().resolve()
    if not pdf.is_file():
        raise SystemExit(f"PDF not found: {pdf}")
    if not drawing.is_file():
        raise SystemExit(f"Drawing not found: {drawing}")
    if pdf.suffix.lower() != ".pdf":
        raise SystemExit(f"Expected a PDF input, got: {pdf}")
    if drawing.suffix.lower() not in (".dxf", ".dwg"):
        raise SystemExit(f"Expected a DXF or DWG drawing, got: {drawing}")

    member = norm_id(member or member_id_from_prompt(prompt) or "")
    if not member:
        raise SystemExit(
            "Could not identify the member in the prompt. Mention a member such as F1, F2, F3..."
        )

    layer_config, config_file = load_layer_config(config_path)
    build_template = build_template_enabled(layer_config)
    rule_set = resolve_rule_set(rule_set_path=rules_path, version=rule_version)
    original_sha256 = compute_sha256(drawing)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    work = PROJECT_ROOT / ".tmp" / "requests" / f"{drawing.stem}-{member}-{stamp}"
    reports_dir = work / "reports"
    output_dir = work / "output"
    reports_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    logger.info(
        "Starting pipeline: member=%s drawing=%s sha256=%s mode=%s output_mode=%s rule_set=%s@%s",
        member, drawing.name, original_sha256,
        "template_build" if build_template else "manual_brief",
        output_mode, rule_set.rule_set_id, rule_set.version,
    )

    spec = build_spec(pdf, prompt, member, rule_set=rule_set, output_mode=output_mode)
    (work / "spec.json").write_text(safe_json(spec), encoding="utf-8")
    (reports_dir / "engineering_report.json").write_text(
        safe_json({
            "rule_set_id": rule_set.rule_set_id,
            "rule_set_version": rule_set.version,
            "rule_set_status": rule_set.status,
            "output_mode": output_mode,
            "engineering_data": spec["engineering_data"],
            "engineering_validation": spec["engineering_validation"],
        }),
        encoding="utf-8",
    )

    is_dwg = drawing.suffix.lower() == ".dwg"
    readable, conv_in, repair_report = _prepare_working_dxf(drawing, work, is_dwg)
    repaired = repair_report.status != RepairStatus.VALID.value

    drawing_info = _inspect_drawing_path(readable, member, spec, matching_config=matching_config)
    (work / "drawing_inspection.json").write_text(safe_json(drawing_info), encoding="utf-8")
    (reports_dir / "geometry_match_report.json").write_text(
        safe_json(drawing_info.get("geometry_match") or {}), encoding="utf-8"
    )

    readiness = assess_readiness(spec, drawing_info)
    (work / "readiness.json").write_text(safe_json(readiness), encoding="utf-8")
    base = _base_summary_fields(
        pdf, drawing, config_file, spec, readiness, repair_report, drawing_info, original_sha256
    )
    warnings = list(repair_report.warnings)

    # ---------------- Manual drawing brief mode (default when flag is false) ----------------
    if not build_template:
        brief, _md = save_manual_brief(
            work, member, spec, readiness, drawing_info, layer_config, pdf, drawing
        )
        # Verify source file remained untouched
        orig_modified = (compute_sha256(drawing) != original_sha256)
        base["original_modified"] = orig_modified
        summary = {
            "ok": not orig_modified,
            "status": "manual_brief_generated" if not orig_modified else "source_integrity_error",
            "mode": "manual_brief",
            "build_template": False,
            "drawing_modified": False,
            "template_built": False,
            "output_path": None,
            "engineering_report_path": str(reports_dir / "engineering_report.json"),
            "drawing_inspection": drawing_info,
            "manual_brief_path": str(work / "manual_brief.md"),
            "manual_brief_json": str(work / "manual_brief.json"),
            "manual_brief": brief,
            "warnings": warnings,
            "work_dir": str(work),
            **base,
        }
        _write_summary(work, {"summary": summary, "readiness": readiness, "drawing_inspection": drawing_info})
        return summary

    # ---------------- Hard Safety Gates for Template Build Mode ----------------
    # Gate 1: DXF repair / integrity check
    if not repair_report.is_safe_for_pipeline:
        summary = {
            "ok": False,
            "status": f"blocked_repair_{repair_report.status.lower()}",
            "mode": "template_build",
            "build_template": True,
            "drawing_modified": False,
            "template_built": False,
            "output_path": None,
            "message": (
                f"Template creation stopped: DXF repair/preflight status is '{repair_report.status}'. "
                "Resolve drawing integrity or review partial recovery before generating details."
            ),
            "engineering_report_path": str(reports_dir / "engineering_report.json"),
            "drawing_inspection": drawing_info,
            "warnings": warnings,
            "errors": repair_report.errors,
            "work_dir": str(work),
            **base,
        }
        _write_summary(work, {"summary": summary, "readiness": readiness, "drawing_inspection": drawing_info})
        return summary

    # Gate 2: Geometry matching ambiguity / mismatch check
    gm_status = drawing_info.get("geometry_match_status")
    if gm_status != MatchStatus.MATCHED.value:
        summary = {
            "ok": False,
            "status": f"blocked_geometry_{str(gm_status).lower()}",
            "mode": "template_build",
            "build_template": True,
            "drawing_modified": False,
            "template_built": False,
            "output_path": None,
            "message": (
                f"Template creation stopped: geometry matching returned '{gm_status}'. "
                f"{drawing_info.get('footing_error') or ''}".strip()
            ),
            "engineering_report_path": str(reports_dir / "engineering_report.json"),
            "drawing_inspection": drawing_info,
            "warnings": warnings,
            "work_dir": str(work),
            **base,
        }
        _write_summary(work, {"summary": summary, "readiness": readiness, "drawing_inspection": drawing_info})
        return summary

    # Gate 3: Engineering rule validation for requested output_mode
    eng_val = spec.get("engineering_validation") or {}
    if not eng_val.get("valid_for_mode", False):
        summary = {
            "ok": False,
            "status": "blocked_engineering_validation",
            "mode": "template_build",
            "build_template": True,
            "drawing_modified": False,
            "template_built": False,
            "output_path": None,
            "message": (
                f"Template creation stopped for output_mode='{output_mode}': "
                + "; ".join(eng_val.get("errors") or ["Engineering validation failed."])
            ),
            "engineering_report_path": str(reports_dir / "engineering_report.json"),
            "drawing_inspection": drawing_info,
            "warnings": warnings,
            "work_dir": str(work),
            **base,
        }
        _write_summary(work, {"summary": summary, "readiness": readiness, "drawing_inspection": drawing_info})
        return summary

    # Gate 4: Pre-build data readiness gate
    if not readiness["ready_to_build_template"]:
        missing_labels = [i["label"] for i in readiness["missing_required_for_template"]]
        summary = {
            "ok": False,
            "status": "blocked_missing_data",
            "mode": "template_build",
            "build_template": True,
            "drawing_modified": False,
            "template_built": False,
            "output_path": None,
            "message": (
                "Template creation was stopped before editing the drawing. Missing required data: "
                + "; ".join(missing_labels)
            ),
            "engineering_report_path": str(reports_dir / "engineering_report.json"),
            "drawing_inspection": drawing_info,
            "warnings": warnings,
            "work_dir": str(work),
            **base,
        }
        _write_summary(work, {"summary": summary, "readiness": readiness, "drawing_inspection": drawing_info})
        return summary

    # ---------------- Generate separate output (never overwrite source by default) ----------------
    if allow_overwrite_source and repaired:
        summary = {
            "ok": False,
            "status": "blocked_overwrite_after_repair",
            "mode": "template_build",
            "build_template": True,
            "drawing_modified": False,
            "template_built": False,
            "output_path": None,
            "message": (
                "Refusing to overwrite the original drawing because repair/recovery was performed. "
                "Write to a separate output file instead."
            ),
            "engineering_report_path": str(reports_dir / "engineering_report.json"),
            "drawing_inspection": drawing_info,
            "warnings": warnings,
            "work_dir": str(work),
            **base,
        }
        _write_summary(work, {"summary": summary, "readiness": readiness, "drawing_inspection": drawing_info})
        return summary

    original_backup = _backup_original(drawing)
    if output_path is not None:
        target_output = Path(output_path).expanduser().resolve()
    elif allow_overwrite_source:
        target_output = drawing
    else:
        target_output = output_dir / f"{drawing.stem}_{member}_detail{drawing.suffix}"

    if target_output == drawing and not allow_overwrite_source:
        raise ValueError(
            "Refusing to overwrite the original drawing without --allow-overwrite-source."
        )

    if is_dwg:
        working_updated_dxf = work / "working" / f"{drawing.stem}_{member}_updated.dxf"
        update_report = update_drawing(
            readable,
            member,
            spec,
            work / "update_report.json",
            config_path,
            output_path=working_updated_dxf,
            matching_config=matching_config,
        )
        if not update_report.get("template_present_after_reload"):
            raise RuntimeError("Detail template block was not found after saving the working DXF.")
        block_name = update_report["block"]
        conv_out = dxf_to_dwg(working_updated_dxf, target_output, version=conv_in.get("version"))
        verify_dxf = work / "working" / "verify.dxf"
        conv_verify = dwg_to_dxf(target_output, verify_dxf)
        verified = _verify_dxf(verify_dxf, block_name)
        if not verified.get("template_present"):
            if target_output == drawing:
                shutil.copy2(original_backup, drawing)
            raise RuntimeError(
                "DWG verification failed (detail template block missing after round trip)."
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
        report = {
            "drawing": str(drawing),
            "output_path": str(target_output),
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
        update_report = update_drawing(
            readable,
            member,
            spec,
            work / "update_report.json",
            config_path,
            output_path=target_output,
            matching_config=matching_config,
        )
        block_name = update_report["block"]
        verified = _verify_dxf(target_output, block_name)
        if not verified.get("template_present"):
            if target_output == drawing:
                shutil.copy2(original_backup, drawing)
            raise RuntimeError("Saved DXF verification failed (detail template block missing).")
        report = {
            "drawing": str(drawing),
            "output_path": str(target_output),
            "drawing_format": "dxf",
            "repaired_input": repaired,
            "update": update_report,
            "verification": verified,
            "original_backup": str(original_backup),
        }

    source_modified = (compute_sha256(drawing) != original_sha256)
    base["original_modified"] = source_modified
    ok = bool(
        readiness["ready_to_build_template"]
        and report["update"].get("layer_config")
        and report["update"].get("template_present_after_reload")
        and report["update"].get("audit_errors", 0) == 0
        and not report["update"].get("added_handles")
        and not report["update"].get("removed_handles")
        and report["verification"].get("template_present")
        and report["verification"].get("audit_errors", 0) == 0
        and (allow_overwrite_source or not source_modified)
    )
    summary = {
        "ok": ok,
        "status": "template_built" if ok else "template_verification_failed",
        "mode": "template_build",
        "build_template": True,
        "drawing_modified": source_modified,
        "template_built": bool(update_report.get("template_present_after_reload")),
        "output_path": str(target_output),
        "original_backup": str(original_backup),
        "engineering_report_path": str(reports_dir / "engineering_report.json"),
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
        "work_dir": str(work),
        **base,
    }
    _write_summary(work, {"summary": summary, "readiness": readiness, "drawing_inspection": drawing_info} | report)
    return summary


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--raw", default=None, help="Raw user message containing the PDF path, drawing path and prompt")
    ap.add_argument("--pdf", default=None)
    ap.add_argument("--drawing", default=None)
    ap.add_argument("--prompt", default="")
    ap.add_argument("--member", default=None)
    ap.add_argument("--config", default=None, help="Path to layer config.md (default: project config.md)")
    ap.add_argument("--output", default=None, help="Separate output DXF/DWG path (defaults to job output dir)")
    ap.add_argument(
        "--output-mode",
        default=OutputMode.PRELIMINARY.value,
        choices=[m.value for m in OutputMode],
        help="Output representation mode (default: PRELIMINARY)",
    )
    ap.add_argument("--rules", default=None, help="Path to YAML engineering rule set file")
    ap.add_argument("--rule-version", default=None, help="Required rule set semantic version")
    ap.add_argument(
        "--allow-overwrite-source",
        action="store_true",
        help="Explicitly allow replacing the source drawing when repair was NOT performed",
    )
    ap.add_argument("--min-match-confidence", type=float, default=None)
    ap.add_argument("--min-ambiguity-gap", type=float, default=None)
    ap.add_argument("--dim-tolerance", type=float, default=None)
    args = ap.parse_args()

    if args.raw:
        r = resolve(args.raw)
        pdf, drawing, prompt = r["pdf"], r["drawing"], r["prompt"]
        if not pdf or not drawing:
            raise SystemExit(
                "Could not find both a PDF path and a DXF/DWG path in the message. "
                "Include the full paths, e.g. \"/path/input.pdf\" \"/path/drawing.dwg\" <request>"
            )
    else:
        pdf, drawing, prompt = args.pdf, args.drawing, args.prompt
    if not pdf or not drawing:
        raise SystemExit("Provide --pdf and --drawing, or --raw with both paths in the message.")

    mc = MatchingConfig()
    if args.min_match_confidence is not None:
        mc.min_confidence = args.min_match_confidence
    if args.min_ambiguity_gap is not None:
        mc.min_ambiguity_gap = args.min_ambiguity_gap
    if args.dim_tolerance is not None:
        mc.dimension_tolerance_ratio = args.dim_tolerance

    summary = process_request(
        pdf,
        drawing,
        prompt,
        member=args.member,
        config_path=args.config,
        output_path=args.output,
        output_mode=args.output_mode,
        rules_path=args.rules,
        rule_version=args.rule_version,
        allow_overwrite_source=args.allow_overwrite_source,
        matching_config=mc,
    )
    print(json.dumps(summary, indent=2))
    raise SystemExit(0 if summary["ok"] else 1)


if __name__ == "__main__":
    main()
