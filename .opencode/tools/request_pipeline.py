#!/usr/bin/env python3
"""Handle one user request: PDF + existing DXF/DWG + natural-language prompt.

The existing drawing is updated IN PLACE (DWG is round-tripped through DXF
and written back over the same file). Only the requested member's detail block
and its block reference are added/updated; a backup of the original drawing is
kept under .tmp/backups/. No new DXF/DWG deliverable is created.

Usage:
    python3 request_pipeline.py --pdf <pdf> --drawing <dxf-or-dwg> --prompt "<request>"
    python3 request_pipeline.py --raw '"<pdf>" "<drawing>" detailed reinforcement diagram for F1 near its footing'
"""
import argparse
import json
import math
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

import ezdxf  # noqa: E402

from convert_dwg import dwg_to_dxf, dxf_to_dwg  # noqa: E402
from extract_inputs import (  # noqa: E402
    extract_pdf, parse_bar_spec, parse_bbs_rows, parse_footing_schedule, safe_json,
)
from repair_structural_dxf import repair  # noqa: E402
from resolve_request import resolve  # noqa: E402
from update_existing_reinforcement import (  # noqa: E402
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
    return 75.0, "default assumption (not stated in footing schedule)", True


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
    """Build one scheduled bar with clear span + two U-bar legs (reference BBS convention)."""
    if not bar:
        return None
    dia = float(bar["dia_mm"])
    spacing = float(bar.get("spacing_mm") or 150.0)
    usable = dist - 2.0 * cover
    count = max(2, int(math.floor(usable / spacing + 1e-6)) + 1)
    clear = max(100.0, span - 2.0 * cover)
    leg = max(100.0, thickness - 2.0 * cover - layer_offset)
    cut = clear + 2.0 * leg
    kgm = round(dia * dia / 162.2, 3)   # BS 8666 unit mass for T12 = 0.888 kg/m
    return {
        "mark": tag, "tag": tag, "role": role, "direction": direction,
        "dia_mm": dia, "spacing_mm": spacing, "count": count,
        "clear_span_mm": round(clear, 1), "leg_mm": round(leg, 1),
        "cut_length_mm": round(cut, 1),
        "weight_kg": round(cut / 1000.0 * kgm * count, 2),
        "kg_per_m": kgm,
    }


def build_spec(pdf_path, prompt, member):
    pdf_path = Path(pdf_path).resolve()
    info = extract_pdf(pdf_path)
    text = info.get("text", "")
    rows = parse_footing_schedule(text)
    wanted = norm_id(member)
    row = next((r for r in rows if norm_id(r["member"]) == wanted), None)
    if row is None:
        available = sorted({r["member"] for r in rows})
        raise RuntimeError(
            f"No footing schedule row for '{member}' was found in {pdf_path.name}. "
            f"Foundation schedule marks detected: {available or 'none'}."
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
    off_b_short = 1.25 * float(b_short["dia_mm"]) if (b_long and b_short) else 0.0
    off_t_short = 1.25 * float(t_short["dia_mm"]) if (t_long and t_short) else 0.0
    bottom_long = _make_bar(b_long, "bottom", "y", L, W, cover, T, "B1", 0.0)
    bottom_short = _make_bar(b_short, "bottom", "x", W, L, cover, T, "B2", off_b_short)
    top_long = _make_bar(t_long, "top", "y", L, W, cover, T, "T1", 0.0)
    top_short = _make_bar(t_short, "top", "x", W, L, cover, T, "T2", off_t_short)

    bars = [b for b in (bottom_long, bottom_short, top_long, top_short) if b]
    # Attach real BBS bar marks from the PDF when present (never guess mark numbers).
    bbs_pdf_rows = parse_bbs_rows(text, wanted)
    if bbs_pdf_rows:
        for bar in bars:
            for r in bbs_pdf_rows:
                if (int(round(float(r["dia_mm"]))) == int(round(bar["dia_mm"]))
                        and abs(float(r["length_mm"]) - float(bar["cut_length_mm"])) <= max(5.0, 0.02 * bar["cut_length_mm"])):
                    bar["bbs_mark"] = str(r["mark"])
                    bar["mark"] = str(r["mark"])
                    bar["bbs_source"] = "PDF BBS"
                    break

    bbs = []
    for bar in bars:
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
    if cover_assumed:
        assumptions.append(
            f"Cover {cover:.0f} mm assumed - the footing schedule does not state it; engineer to confirm."
        )
    else:
        assumptions.append(f"Cover {cover:.0f} mm from {cover_source}.")
    assumptions.append(
        "Bar shape = clear span + 2 x U-legs (legs = footing thickness - 2 x cover; secondary mat reduced by 1.25 dia), matching the reference BBS; verify before fabrication."
    )
    assumptions.append("Bar counts = floor((distribution span - 2 x cover) / spacing) + 1; spacing assumed to start at cover.")
    if not top_long and not top_short:
        assumptions.append("No top reinforcement is specified for this footing in the schedule; none shown.")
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
    inserts = [e for e in msp.query("INSERT") if e.dxf.name == block_name]
    block_layers = []
    if block_name in doc.blocks:
        block_layers = sorted({
            str(e.dxf.get("layer", "")) for e in doc.blocks.get(block_name)
            if e.dxf.get("layer")
        })
    auditor = doc.audit()
    return {
        "readable": True,
        "modelspace_entities": len(msp),
        "insert_present": len(inserts) >= 1,
        "insert_position": [round(inserts[0].dxf.insert.x, 3), round(inserts[0].dxf.insert.y, 3)] if inserts else None,
        "insert_layers": sorted({str(e.dxf.layer) for e in inserts}),
        "block_entity_layers": block_layers,
        "layer_count": len(doc.layers),
        "audit_errors": len(auditor.errors),
    }


def process_request(pdf, drawing, prompt, member=None, position="auto", config_path=None):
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

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    work = PROJECT_ROOT / ".tmp" / "requests" / f"{drawing.stem}-{member}-{stamp}"
    work.mkdir(parents=True, exist_ok=True)
    spec = build_spec(pdf, prompt, member)
    (work / "spec.json").write_text(safe_json(spec), encoding="utf-8")

    original_backup = _backup_original(drawing)
    is_dwg = drawing.suffix.lower() == ".dwg"
    warnings = []

    if is_dwg:
        working_dxf = work / "source.dxf"
        conv_in = dwg_to_dxf(drawing, working_dxf)
        readable = working_dxf
        repaired = False
        try:
            ezdxf.readfile(str(readable))
        except Exception:
            repaired_path = work / "source_repaired.dxf"
            repair(str(readable), repaired_path, work / "repair_report.json")
            readable = repaired_path
            repaired = True
        update_report = update_drawing(readable, member, spec, position, work / "update_report.json", config_path)
        if not update_report.get("insert_present_after_reload"):
            raise RuntimeError("Detail block insert was not found after saving the working DXF.")
        block_name = update_report["block"]
        # Write the edited DXF back over the original DWG.
        conv_out = dxf_to_dwg(readable, drawing, version=conv_in.get("version"))
        # Verify the DWG round trip by converting it once more and reopening.
        verify_dxf = work / "verify.dxf"
        conv_verify = dwg_to_dxf(drawing, verify_dxf)
        verified = _verify_dxf(verify_dxf, block_name)
        if not verified.get("insert_present"):
            shutil.copy2(original_backup, drawing)
            raise RuntimeError(
                "DWG verification failed (detail block missing after round trip); original DWG was restored from backup."
            )
        if verified.get("modelspace_entities") != update_report.get("modelspace_entities_after"):
            warnings.append(
                "DWG round-trip entity count differs: edited DXF "
                f"{update_report.get('modelspace_entities_after')} vs verified DWG {verified.get('modelspace_entities')}"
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
        readable = drawing
        repaired = False
        try:
            ezdxf.readfile(str(readable))
        except Exception:
            repaired_path = work / "source_repaired.dxf"
            repair(str(readable), repaired_path, work / "repair_report.json")
            readable = repaired_path
            repaired = True
        update_report = update_drawing(readable, member, spec, position, work / "update_report.json", config_path)
        if repaired:
            shutil.copy2(readable, drawing)
        block_name = update_report["block"]
        verified = _verify_dxf(drawing, block_name)
        if not verified.get("insert_present"):
            shutil.copy2(original_backup, drawing)
            raise RuntimeError("Saved DXF verification failed (detail block missing); original DXF was restored.")
        report = {
            "drawing": str(drawing),
            "drawing_format": "dxf",
            "repaired_input": repaired,
            "update": update_report,
            "verification": verified,
            "original_backup": str(original_backup),
        }

    ok = bool(
        report["update"].get("layer_config")
        and report["update"].get("insert_present_after_reload")
        and report["update"].get("audit_errors", 0) == 0
        and not report["update"].get("removed_handles")
        and report["verification"].get("insert_present")
        and report["verification"].get("audit_errors", 0) == 0
    )
    summary = {
        "ok": ok,
        "member": member,
        "pdf": str(pdf),
        "drawing": str(drawing),
        "original_backup": str(original_backup),
        "geometry_mm": spec["geometry"],
        "cover_mm": spec["cover_mm"],
        "cover_assumed": spec["cover_assumed"],
        "detail_options": spec.get("options"),
        "column_source": report["update"].get("column_source"),
        "level_info": report["update"].get("level_info"),
        "bars": {
            k: {kk: spec[k][kk] for kk in ("mark", "dia_mm", "spacing_mm", "count", "cut_length_mm", "weight_kg", "direction")}
            for k in ("bottom_long", "bottom_short", "top_long", "top_short") if spec.get(k)
        },
        "detail_block": report["update"]["block"],
        "insert": report["update"]["insert"],
        "placement": report["update"]["placement"],
        "placement_direction": report["update"].get("placement_direction"),
        "placement_gap": report["update"].get("placement_gap"),
        "placement_collisions": report["update"].get("placement_collisions"),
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
        "assumptions": spec["assumptions"],
        "warnings": warnings,
        "work_dir": str(work),
    }
    (work / "summary.json").write_text(safe_json(report | {"summary": summary}), encoding="utf-8")
    return summary


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--raw", default=None, help="Raw user message containing the PDF path, drawing path and prompt")
    ap.add_argument("--pdf", default=None)
    ap.add_argument("--drawing", default=None)
    ap.add_argument("--prompt", default="")
    ap.add_argument("--member", default=None)
    ap.add_argument("--position", default="auto")
    ap.add_argument("--config", default=None, help="Path to layer config.md (default: project config.md)")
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

    summary = process_request(pdf, drawing, prompt, args.member, args.position, args.config)
    print(json.dumps(summary, indent=2))
    raise SystemExit(0 if summary["ok"] else 1)


if __name__ == "__main__":
    main()
