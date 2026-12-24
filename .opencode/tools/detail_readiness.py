#!/usr/bin/env python3
"""Pre-build data readiness check and junior-engineer manual drawing brief.

This module intentionally never invents missing drawing values. It classifies
every value needed for the reinforcement detail as provided, explicitly absent
(e.g. a schedule cell marked ``-`` for no top bars), or missing, then either
allows template creation (only when required data is complete) or produces a
clear step-by-step manual drafting brief.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from extract_inputs import is_none_token

NONE_LABEL = "**MISSING — CONFIRM BEFORE DRAWING**"

BAR_DEFS = [
    {
        "field": "bottom_long",
        "tag": "B1",
        "title": "Bottom long bars (B1)",
        "orientation": "runs along Length (Y direction; vertical on plan)",
        "required": True,
    },
    {
        "field": "bottom_short",
        "tag": "B2",
        "title": "Bottom short bars (B2)",
        "orientation": "runs along Width (X direction; horizontal on plan)",
        "required": True,
    },
    {
        "field": "top_long",
        "tag": "T1",
        "title": "Top long bars (T1)",
        "orientation": "runs along Length (Y direction; vertical on plan)",
        "required": False,
    },
    {
        "field": "top_short",
        "tag": "T2",
        "title": "Top short bars (T2)",
        "orientation": "runs along Width (X direction; horizontal on plan)",
        "required": False,
    },
]

LAYER_GUIDE = [
    ("concrete_outline", "Visible concrete/footing outline (plan + section)"),
    ("cover", "Concrete cover offset line/rectangle"),
    ("scheduled_rebar", "Scheduled reinforcement bars and bar dots"),
    ("leader", "Callout leader lines, ticks and underlines"),
    ("title_text", "Detail titles (FOOTING-<member> / SECTION-<member>)"),
    ("body_text", "Bar call-outs, U-bar shape values and cover annotation"),
    ("dimension", "All dimensions (real DIMENSION entities)"),
    ("scale_text", "Scale labels (e.g. SCALE 1:25)"),
    ("section_mark", "Section marks/symbols"),
    ("elevation_mark", "Elevation marker (only when T.O.F exists)"),
    ("concrete_hatch", "Column concrete hatch in plan"),
    ("schedule_text", "BBS table text (only if requested in the prompt)"),
    ("schedule_frame", "BBS table frame (only if requested in the prompt)"),
]


def _norm_key(value):
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _fmt(value, digits=1):
    try:
        v = float(value)
    except Exception:
        return None
    if abs(v - round(v)) < 1e-6:
        return str(int(round(v)))
    return f"{v:.{digits}f}".rstrip("0").rstrip(".")


def _mm(value):
    s = _fmt(value)
    return f"{s} mm" if s is not None else NONE_LABEL


def _shown(value):
    if value is None:
        return "**MISSING**"
    s = _fmt(value)
    return s if s is not None else str(value)


def _positive(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _item(items, field, label, status, value=None, source="", reason="", how_to_supply="",
          blocks_template=False, required_for_manual=False):
    entry = {
        "field": field,
        "label": label,
        "status": status,
        "value": value,
        "source": source,
        "reason": reason,
        "how_to_supply": how_to_supply,
        "blocks_template": bool(blocks_template),
        "required_for_manual_drawing": bool(required_for_manual),
    }
    if status in {"missing", "invalid", "optional_missing"}:
        if blocks_template or required_for_manual:
            entry["severity"] = "blocking"
        else:
            entry["severity"] = "optional"
    items.append(entry)
    return entry


def _assess_bar(items, spec, bar_def):
    field = bar_def["field"]
    tag = bar_def["tag"]
    title = bar_def["title"]
    required = bar_def["required"]
    raw = (spec.get("raw_schedule") or {}).get(field)
    bar = spec.get(field)
    token_display = "" if raw is None else str(raw)

    if raw is None or str(raw).strip() == "":
        _item(
            items, field, f"{title} (schedule cell)",
            "missing",
            value={"tag": tag, "schedule_cell": token_display or None},
            source="PDF foundation schedule",
            reason="The schedule cell for this bar direction is blank or absent.",
            how_to_supply=(
                "Provide the bar diameter and spacing in the schedule (e.g. T12@150) "
                "or state them explicitly in the prompt."
            ),
            blocks_template=True,
            required_for_manual=True,
        )
        return

    if is_none_token(raw):
        if not required:
            _item(
                items, field, title, "confirmed_none",
                value={"tag": tag, "schedule_cell": token_display, "note": "explicitly no bar in schedule"},
                source="PDF foundation schedule (explicit '-' / N/A cell)",
            )
            return
        _item(
            items, field, title,
            "missing",
            value={"tag": tag, "schedule_cell": token_display},
            source="PDF foundation schedule",
            reason=f"The schedule marks this required bottom bar as none ({token_display!r}).",
            how_to_supply="Confirm the required bottom reinforcement diameter and spacing.",
            blocks_template=True,
            required_for_manual=True,
        )
        return

    if bar is None or bar.get("dia_mm") is None:
        _item(
            items, field, title,
            "invalid",
            value={"tag": tag, "schedule_cell": token_display},
            source="PDF foundation schedule",
            reason=f"Could not read a bar diameter and spacing from schedule cell {token_display!r}.",
            how_to_supply="Correct the schedule cell or state the bar size/spacing in the prompt (e.g. T12@150).",
            blocks_template=True,
            required_for_manual=True,
        )
        return

    spacing = bar.get("spacing_mm")
    if spacing is None:
        _item(
            items, field, title,
            "missing",
            value={"tag": tag, "schedule_cell": token_display, "dia_mm": bar.get("dia_mm")},
            source="PDF foundation schedule",
            reason=f"Diameter T{_fmt(bar.get('dia_mm'))} is given but bar spacing is missing.",
            how_to_supply="State the bar spacing (e.g. @150 mm) in the schedule or prompt.",
            blocks_template=True,
            required_for_manual=True,
        )
        return

    if spacing <= 0 or bar.get("dia_mm") <= 0:
        _item(
            items, field, title,
            "invalid",
            value={"tag": tag, "schedule_cell": token_display},
            source="PDF foundation schedule",
            reason="Bar diameter and spacing must both be greater than zero.",
            how_to_supply="Confirm the bar diameter and spacing.",
            blocks_template=True,
            required_for_manual=True,
        )
        return

    _item(
        items, field, title, "provided",
        value={
            "tag": tag,
            "dia_mm": bar.get("dia_mm"),
            "spacing_mm": spacing,
            "schedule_cell": token_display,
        },
        source="PDF foundation schedule",
    )


def assess_readiness(spec, drawing_info):
    """Return a structured readiness report for the supplied spec and drawing inspection."""
    items = []
    geo = spec.get("geometry") or {}

    # Geometry from the PDF schedule
    for key, label in (
        ("width_mm", "Footing width (plan X direction)"),
        ("length_mm", "Footing length (plan Y direction)"),
        ("thickness_mm", "Footing thickness (section depth)"),
    ):
        val = geo.get(key)
        if _positive(val):
            _item(items, f"geometry.{key}", label, "provided", value=val,
                  source="PDF foundation schedule")
        else:
            _item(
                items, f"geometry.{key}", label, "missing",
                value=None, source="PDF foundation schedule",
                reason="Footing schedule dimension was not found or is not a positive number.",
                how_to_supply="Confirm the footing schedule row or state the dimension in the prompt.",
                blocks_template=True, required_for_manual=True,
            )

    # Cover (never defaulted)
    cover = spec.get("cover_mm")
    if cover is None:
        _item(
            items, "cover_mm", "Concrete cover", "missing", value=None,
            source="user prompt or PDF schedule",
            reason="No concrete cover value was stated in the prompt or found in the PDF schedule.",
            how_to_supply="State the cover explicitly in the prompt (e.g. 'cover 75 mm') or in the schedule notes.",
            blocks_template=True, required_for_manual=True,
        )
    elif not _positive(cover):
        _item(
            items, "cover_mm", "Concrete cover", "invalid", value=cover,
            source=spec.get("cover_source") or "prompt/PDF",
            reason="Cover must be a positive number in mm.",
            how_to_supply="State a valid concrete cover in mm.",
            blocks_template=True, required_for_manual=True,
        )
    else:
        limit_ok = True
        dims = [geo.get("width_mm"), geo.get("length_mm"), geo.get("thickness_mm")]
        if all(_positive(v) for v in dims) and cover >= min(dims) / 2.0:
            limit_ok = False
        if not limit_ok:
            _item(
                items, "cover_mm", "Concrete cover", "invalid", value=cover,
                source=spec.get("cover_source") or "prompt/PDF",
                reason="Cover is too large for the footing dimensions (must be less than half the smallest dimension).",
                how_to_supply="Confirm the correct cover value.",
                blocks_template=True, required_for_manual=True,
            )
        else:
            _item(items, "cover_mm", "Concrete cover", "provided", value=cover,
                  source=spec.get("cover_source") or "prompt/PDF")

    # Reinforcement (both bottom directions required; top direction must be provided or explicitly none)
    for bar_def in BAR_DEFS:
        _assess_bar(items, spec, bar_def)

    # Drawing-derived data
    if drawing_info.get("footing_found"):
        _item(
            items, "drawing_footing_footprint", "Target footing label and footprint in drawing",
            "provided",
            value={
                "label": drawing_info.get("found_label"),
                "footing_rect": drawing_info.get("footing_rect"),
                "footing_layer": drawing_info.get("footing_layer"),
                "drawing_scale": drawing_info.get("drawing_scale"),
            },
            source="existing drawing",
        )
    else:
        _item(
            items, "drawing_footing_footprint", "Target footing label and footprint in drawing",
            "missing", value=None, source="existing drawing",
            reason=drawing_info.get("footing_error") or "Footing label/closed outline was not found in the drawing.",
            how_to_supply=(
                "Use a drawing where the member label and its closed footing outline exist, "
                "or correct the drawing. The manual brief can still use schedule dimensions, "
                "but template creation cannot anchor the detail without this."
            ),
            blocks_template=True, required_for_manual=False,
        )

    column = drawing_info.get("column")
    if column:
        _item(
            items, "column_outline", "Column size and position inside footing", "provided",
            value=column, source="existing drawing (COL layer)",
        )
    else:
        _item(
            items, "column_outline", "Column size and position inside footing",
            "missing", value=None, source="existing drawing (COL layer, e.g. S-COLS)",
            reason="No closed column rectangle was found inside the footing footprint in the supplied drawing.",
            how_to_supply=(
                "Draw/provide the column outline inside the footing on a COL layer (e.g. S-COLS) "
                "in the supplied drawing, then rerun. Do not use a made-up default column."
            ),
            blocks_template=True, required_for_manual=True,
        )

    level = drawing_info.get("level_info") or {}
    if level.get("tof"):
        _item(items, "level_tof", "Top of footing (T.O.F) level", "provided",
              value=level.get("tof"), source=level.get("source") or "drawing/prompt")
    else:
        _item(
            items, "level_tof", "Top of footing (T.O.F) level", "optional_missing",
            value=None, source="drawing/prompt",
            reason="No T.O.F value was found in the drawing or prompt.",
            how_to_supply=(
                "Optional: state the T.O.F in the prompt (e.g. 'T.O.F -1.500 m') or drawing; "
                "otherwise omit the T.O.F level text and keep only the thickness note."
            ),
            blocks_template=False, required_for_manual=False,
        )

    bbs_found = any(
        (spec.get(field) or {}).get("bbs_mark")
        for field in ("bottom_long", "bottom_short", "top_long", "top_short")
    )
    if bbs_found:
        _item(items, "bbs_bar_marks", "BBS mark numbers", "provided",
              source="PDF bar bending schedule")
    else:
        _item(
            items, "bbs_bar_marks", "BBS mark numbers", "optional_missing", value=None,
            source="PDF bar bending schedule",
            reason="PDF has no BBS mark numbers for these bars; callouts will use position tags B1/B2/T1/T2.",
            how_to_supply="Optional: supply a BBS with mark numbers if numbered callouts are required.",
            blocks_template=False, required_for_manual=False,
        )

    missing = [i for i in items if i["status"] in {"missing", "invalid", "optional_missing"}]
    blocking_template = [i for i in missing if i.get("blocks_template")]
    blocking_manual = [i for i in missing if i.get("required_for_manual_drawing")]
    optional = [i for i in missing if not i.get("blocks_template") and not i.get("required_for_manual_drawing")]

    return {
        "items": items,
        "missing_data": missing,
        "missing_required_for_template": blocking_template,
        "missing_required_for_manual_drawing": blocking_manual,
        "optional_missing": optional,
        "ready_to_build_template": len(blocking_template) == 0,
        "ready_to_draw_manually": len(blocking_manual) == 0,
        "missing_count": len(missing),
    }


def _item_for(readiness, field):
    return next((i for i in readiness["items"] if i["field"] == field), None)


def _bar_callout(bar):
    if not bar:
        return None
    if bar.get("dia_mm") is None or bar.get("spacing_mm") is None or bar.get("count") is None:
        return None
    parts = [str(int(bar["count"])), f"T{_fmt(bar['dia_mm'])}"]
    if bar.get("bbs_mark"):
        parts.append(str(bar["bbs_mark"]))
    parts.append(_fmt(bar["spacing_mm"]))
    return "-".join(parts) + " " + str(bar.get("tag") or bar.get("mark") or "")


def _reinforcement_brief(spec, readiness):
    rows = []
    for bar_def in BAR_DEFS:
        field = bar_def["field"]
        item = _item_for(readiness, field)
        bar = spec.get(field)
        status = item["status"] if item else "missing"
        raw = (spec.get("raw_schedule") or {}).get(field)
        row = {
            "field": field,
            "tag": bar_def["tag"],
            "title": bar_def["title"],
            "orientation": bar_def["orientation"],
            "required": bar_def["required"],
            "status": status,
            "schedule_cell": raw,
            "missing_reason": item.get("reason") if item else None,
            "dia_mm": None,
            "spacing_mm": None,
            "count": None,
            "clear_span_mm": None,
            "leg_mm": None,
            "cut_length_mm": None,
            "callout_text": None,
            "shape_text": None,
            "source": item.get("source") if item else None,
        }
        if status == "provided" and bar:
            callout = _bar_callout(bar)
            row.update({
                "dia_mm": bar.get("dia_mm"),
                "spacing_mm": bar.get("spacing_mm"),
                "count": bar.get("count"),
                "clear_span_mm": bar.get("clear_span_mm"),
                "leg_mm": bar.get("leg_mm"),
                "cut_length_mm": bar.get("cut_length_mm"),
                "callout_text": callout,
                "shape_text": (
                    f"U-bar: clear span {_fmt(bar.get('clear_span_mm'))} mm between legs, "
                    f"legs {_fmt(bar.get('leg_mm'))} mm each"
                    if bar.get("clear_span_mm") is not None and bar.get("leg_mm") is not None
                    else None
                ),
            })
        elif status == "confirmed_none":
            row["note"] = "Schedule explicitly marks this direction as none/N/A; do not draw bars here."
        rows.append(row)
    return rows


def _layer_guidance(layer_config):
    objects = {_norm_key(k): v for k, v in (layer_config.get("objects") or {}).items()}
    layers = {}
    for entry in layer_config.get("layers") or []:
        layers[_norm_key(entry.get("name"))] = entry
    out = []
    for key, use in LAYER_GUIDE:
        layer = objects.get(_norm_key(key))
        if not layer:
            continue
        props = layers.get(_norm_key(layer), {})
        out.append({
            "object": key,
            "use": use,
            "layer": layer,
            "color": props.get("color"),
            "aci": props.get("aci"),
            "linetype": props.get("linetype_label") or props.get("linetype"),
        })
    return out



def build_manual_drawing_brief(member, spec, readiness, drawing_info, layer_config,
                               pdf_path, drawing_path):
    """Create a structured manual drawing brief plus a readable Markdown version."""
    geo = spec.get("geometry") or {}
    W, L, T = geo.get("width_mm"), geo.get("length_mm"), geo.get("thickness_mm")
    cover = spec.get("cover_mm")
    column = drawing_info.get("column")
    level = drawing_info.get("level_info") or {}
    tof = level.get("tof")
    reinforcement = _reinforcement_brief(spec, readiness)
    by_field = {r["field"]: r for r in reinforcement}
    layers = _layer_guidance(layer_config)

    def rv(field):
        return by_field[field]

    # -------- Plan drawing steps --------
    plan_steps = []
    plan_steps.append(
        "Create the detail block/space named `REBAR_DETAIL_{member}` (or manual detail area) and use ONLY the "
        "standard layers listed in the layer table below. Do not create ad-hoc layers such as `REBAR_DETAIL_{member}`.".format(member=member)
    )
    if _positive(W) and _positive(L):
        plan_steps.append(
            f"**Concrete outline (plan):** draw a rectangle **{_fmt(W)} mm wide (X, horizontal) × "
            f"{_fmt(L)} mm long (Y, vertical)** on layer `Conc. Out line`. Use the real dimensions in mm; "
            "keep the plan oriented as shown (width horizontal, length vertical)."
        )
    else:
        plan_steps.append(
            "**Concrete outline (plan):** width and/or length is MISSING. Do not draw the outline until the "
            "footing schedule dimensions are confirmed."
        )
    if _positive(cover):
        plan_steps.append(
            f"**Cover offset line:** offset the outer rectangle inward by **{_fmt(cover)} mm on all four sides** "
            "and draw it closed on layer `Cover`."
        )
    else:
        plan_steps.append(
            "**Cover offset line:** cover is MISSING. Stop and confirm the concrete cover before drawing the cover line."
        )
    if column:
        plan_steps.append(
            f"**Column outline + hatch:** draw the column rectangle **{_fmt(column.get('width_mm'))} mm wide (X) × "
            f"{_fmt(column.get('length_mm'))} mm long (Y)** with its bottom-left corner **{_fmt(column.get('offset_from_left_mm'))} mm "
            f"from the footing left edge** and **{_fmt(column.get('offset_from_bottom_mm'))} mm from the footing bottom edge** "
            "(measured from the outer footing face). Draw the outline on `Conc. Out line` and add a solid hatch on `Hatch`."
        )
    else:
        plan_steps.append(
            "**Column outline + hatch:** column size/position is MISSING. Do not draw a default column; obtain the "
            "column outline from the structural plan/S-COLS layer and confirm it inside the footing."
        )

    def bar_step(field, position_instruction):
        row = rv(field)
        if row["status"] == "provided":
            derived_missing = any(
                row.get(k) is None for k in
                ("count", "clear_span_mm", "leg_mm", "cut_length_mm", "callout_text")
            )
            if derived_missing:
                return (
                    f"**{row['title']}:** schedule gives **{_fmt(row['dia_mm'])} mm dia @ "
                    f"{_fmt(row['spacing_mm'])} mm c/c** ({row['orientation']}), but bar count / clear span / "
                    f"leg / callout cannot be finalized because another required value is missing (see missing-data "
                    f"list, e.g. cover). Do NOT draw this bar until those values are confirmed."
                )
            return (
                f"**{row['title']}:** draw one representative bar located **{position_instruction}**. "
                f"Direction: {row['orientation']}. Show 90° hooks/end markers and dots at the cover line on `REBARS`. "
                f"Dimensions: **{_fmt(row['dia_mm'])} mm dia @ {_fmt(row['spacing_mm'])} mm c/c**, "
                f"**{row['count']} bars**, clear span **{_fmt(row['clear_span_mm'])} mm**, legs **{_fmt(row['leg_mm'])} mm** "
                f"(cut length {_fmt(row['cut_length_mm'])} mm). "
                f"Callout text: `{row['callout_text']}` on `Text 2.5mm` with underlined leader on `Leader Lines`; "
                f"draw compact U-bar shape sketch on `REBARS` with clear span `{_fmt(row['clear_span_mm'])}` below and "
                f"leg values `{_fmt(row['leg_mm'])}` / `({_fmt(row['leg_mm'])})` rotated either side."
            )
        if row["status"] == "confirmed_none":
            return (
                f"**{row['title']}:** confirmed NO bars in the schedule ({row['schedule_cell']!r}). "
                "Do not draw bars in this direction."
            )
        return (
            f"**{row['title']}:** {NONE_LABEL}. Reason: {row.get('missing_reason') or 'data missing'}. "
            "Do not draw bars or guess values until confirmed."
        )

    plan_steps.append(
        "**Plan reinforcement (schematic, not a full grid):** draw one representative bar per available direction, "
        "with hooks and dots as follows:"
    )
    plan_steps.append(
        "  - " + bar_step("bottom_long", "vertical bar about 22% of footing width from the left edge")
    )
    plan_steps.append(
        "  - " + bar_step("bottom_short", "horizontal bar about 24% of footing length from the bottom edge")
    )
    plan_steps.append(
        "  - " + bar_step("top_long", "vertical bar about 78% of footing width from the left edge")
    )
    plan_steps.append(
        "  - " + bar_step("top_short", "horizontal bar about 76% of footing length from the bottom edge")
    )
    if _positive(W) and _positive(L):
        plan_steps.append(
            f"**Plan dimensions:** add a horizontal overall width dimension **{_fmt(W)} mm** below the plan and an "
            f"overall length dimension **{_fmt(L)} mm** to the side (or as per sheet). Use real DXF `DIMENSION` entities "
            "on layer `DIM` — do not explode to plain lines/text."
        )
    else:
        plan_steps.append(
            "**Plan dimensions:** width/length MISSING — do not add fabricated dimensions; confirm schedule first."
        )
    if tof:
        plan_steps.append(
            f"**Elevation marker:** draw the elevation symbol on `Elevation Mark` with text **{tof}** and "
            f"**{_fmt(T)}mm THK** on `Text 2.5mm`."
        )
    elif _positive(T):
        plan_steps.append(
            f"**Elevation marker:** T.O.F is optional and NOT found — do not invent a level. Show only the thickness "
            f"note **{_fmt(T)}mm THK** beside the marker on `Text 2.5mm`, or leave the level text off."
        )
    else:
        plan_steps.append("**Elevation marker:** thickness is MISSING; do not invent thickness/level wording.")
    plan_steps.append(
        f"**Section marks, title and scale:** place section markers left/right of the plan at mid-length on "
        f"`Section Mark`, labelled `{member}`. Add title `FOOTING-{member}` (underlined) on `Text 5.0mm` and "
        "`SCALE 1:25` (or the existing sheet detail scale) on `Text Scale 2.5`."
    )

    # -------- Section drawing steps --------
    section_steps = []
    if _positive(W) and _positive(T):
        section_steps.append(
            f"**Footing section outline:** below the plan draw a rectangle **{_fmt(W)} mm wide × {_fmt(T)} mm thick (deep)** "
            "on `Conc. Out line`, aligned left/right with the plan."
        )
    else:
        section_steps.append(
            "**Footing section outline:** width and/or thickness is MISSING. Do not draw the section until confirmed."
        )
    if column:
        section_steps.append(
            f"**Column stub:** draw the column stub above the footing with width **{_fmt(column.get('width_mm'))} mm** "
            f"(same horizontal position as the plan column; left offset {_fmt(column.get('offset_from_left_mm'))} mm from "
            "the footing left edge) on `Conc. Out line`. Extend a broken stub upward and dimension the column width above "
            "it on `DIM`."
        )
    else:
        section_steps.append(
            "**Column stub:** column size/position is MISSING — do not use a made-up stub; confirm column dimensions first."
        )
    if _positive(cover) and _positive(W) and _positive(T):
        b_short = rv("bottom_short")
        b_long = rv("bottom_long")
        bottom_parts = [
            "**Bottom reinforcement in section:** draw the bottom U-bar horizontally across the footing width on `REBARS`, "
            f"with the bar outer face **{_fmt(cover)} mm** from the bottom and side faces and legs turning up to "
            f"**{_fmt(cover)} mm** from the top face."
        ]
        if b_short["status"] == "provided":
            bottom_parts.append(
                f"The bar spanning the section width is **{b_short['tag']} (bottom short)**: "
                f"clear span **{_fmt(b_short['clear_span_mm'])} mm**, legs **{_fmt(b_short['leg_mm'])} mm**, "
                f"callout `{b_short['callout_text']}`."
            )
        if b_long["status"] == "provided":
            bottom_parts.append(
                f"Show perpendicular bottom long bars **{b_long['tag']}** as filled dots evenly across the width: "
                f"**{b_long['count']} dots** at **{_fmt(b_long['spacing_mm'])} mm c/c** "
                f"(callout `{b_long['callout_text']}`)."
            )
        bottom_parts.append("Use the same callout text/layers as the plan.")
        section_steps.append(" ".join(bottom_parts))
    else:
        section_steps.append(
            "**Bottom reinforcement in section:** cover, width or thickness is MISSING — do not draw reinforcement geometry "
            "until values are confirmed."
        )
    top_rows = [rv("top_long"), rv("top_short")]
    any_top = any(r["status"] == "provided" for r in top_rows)
    missing_top = [r for r in top_rows if r["status"] in {"missing", "invalid"}]
    if any_top:
        top_callouts = [
            f"`{r['callout_text']}`" for r in top_rows
            if r["status"] == "provided" and r.get("callout_text")
        ]
        callout_note = (
            "Callout: " + "; ".join(top_callouts) + "."
            if top_callouts else
            "Callout cannot be finalized until missing cover/geometry is confirmed; do not draw guessed callout values."
        )
        section_steps.append(
            "**Top reinforcement in section (if provided):** draw the top bar at cover from the top face across the width "
            "with down-turned legs to top of bottom cover on `REBARS`; show perpendicular top bars as dots where applicable. "
            + callout_note
        )
    elif missing_top:
        section_steps.append(
            "**Top reinforcement in section:** top-bar information is MISSING — confirm whether top bars are required "
            "before drawing the section."
        )
    else:
        section_steps.append(
            "**Top reinforcement in section:** schedule confirms no top bars — do not draw top reinforcement."
        )
    if _positive(W) and _positive(T):
        cover_annotation = (
            f"**{_fmt(cover)} / COVER**" if cover is not None else "**MISSING — confirm cover before adding the cover annotation**"
        )
        section_steps.append(
            f"**Section dimensions and cover note:** add thickness **{_fmt(T)} mm** vertically on the left, width "
            f"**{_fmt(W)} mm** horizontally below, and column width above the stub — all on `DIM`. Add cover annotation "
            f"{cover_annotation} near the bottom bar using `Text 2.5mm`."
        )
    else:
        section_steps.append("**Section dimensions:** width/thickness/cover missing — do not fabricate dimensions.")
    if tof:
        section_steps.append(
            f"**Section level marker:** show T.O.F **{tof}** on the section using `Elevation Mark` / `Text 2.5mm`."
        )
    else:
        section_steps.append(
            "**Section level marker:** T.O.F not found (optional) — omit the level marker unless confirmed."
        )
    section_steps.append(
        f"**Section title and scale:** add title `SECTION-{member}` on `Text 5.0mm` and `SCALE 1:25` "
        "on `Text Scale 2.5` below the section."
    )

    qa = [
        "All required values above are available (no **MISSING** items remain); any missing value has been confirmed by the engineer, not guessed.",
        "Footing width, length and thickness match the PDF schedule row exactly.",
        "Column size and position match the structural plan / S-COLS outline (no default column).",
        "Cover matches the prompt or schedule note; cover offset line is inset equally on all four sides.",
        "Bottom bars exist in both directions; top bars are either fully specified or confirmed absent.",
        "Bar callout wording matches `count-Tdia-[mark-]spacing tag`; BBS mark numbers are only included when provided in the PDF.",
        "Bar shape values (clear span, legs, cut length) agree with the stated cover and thickness.",
        "All dimensions are real `DIMENSION` entities on layer `DIM`.",
        "Every drawn object uses its exact mapped layer from the table; no ad-hoc layers were created.",
        "Titles, scale, section marks and elevation marker (only if T.O.F exists) are complete and readable.",
    ]

    brief = {
        "member": member,
        "mode": "manual_drawing_brief",
        "source_pdf": str(pdf_path),
        "existing_drawing": str(drawing_path),
        "drawing_modified": False,
        "ready_to_draw_manually": readiness["ready_to_draw_manually"],
        "ready_to_build_template": readiness["ready_to_build_template"],
        "missing_data": readiness["missing_data"],
        "dimensions": {
            "width_x_mm": W,
            "length_y_mm": L,
            "thickness_mm": T,
            "cover_mm": cover,
            "cover_source": spec.get("cover_source"),
            "tof": tof,
            "tof_source": level.get("source"),
            "column": column,
            "existing_drawing_footing_reference": {
                "found": drawing_info.get("footing_found"),
                "label": drawing_info.get("found_label"),
                "footing_rect": drawing_info.get("footing_rect"),
                "footing_layer": drawing_info.get("footing_layer"),
                "drawing_scale": drawing_info.get("drawing_scale"),
                "error": drawing_info.get("footing_error"),
            },
        },
        "reinforcement": reinforcement,
        "plan_steps": plan_steps,
        "section_steps": section_steps,
        "layers": layers,
        "derived_rules_and_assumptions": list(spec.get("assumptions") or []),
        "qa_checklist": qa,
        "detail_options": dict(spec.get("options") or {}),
    }

    # -------- Readable Markdown brief --------
    md = []
    md.append(f"# Manual Reinforcement Detail Brief — {member}")
    md.append("")
    md.append(f"- **Source PDF:** `{pdf_path}`")
    md.append(f"- **Existing drawing (NOT modified):** `{drawing_path}`")
    md.append(f"- **Mode:** manual drawing brief (`build_template = false` in `config.md`)")
    md.append(f"- **Ready to draw manually:** {'YES' if readiness['ready_to_draw_manually'] else 'NO — resolve missing items first'}")
    md.append("")
    md.append("## Missing / unconfirmed data")
    md.append("")
    if not readiness["missing_data"]:
        md.append("None — all required data is present.")
    else:
        for item in readiness["missing_data"]:
            sev = item.get("severity", "optional")
            tag = "BLOCKING" if sev == "blocking" else "OPTIONAL"
            md.append(f"- **[{tag}] {item['label']}** — {item.get('reason')}")
            if item.get("how_to_supply"):
                md.append(f"  - How to supply: {item['how_to_supply']}")
    md.append("")
    md.append("## Confirmed data to draw")
    md.append("")
    md.append("| Item | Value | Source |")
    md.append("| --- | --- | --- |")
    md.append(f"| Member mark | **{member}** | User prompt |")
    md.append(f"| Footing width (X, horizontal) | {_mm(W)} | PDF schedule |")
    md.append(f"| Footing length (Y, vertical) | {_mm(L)} | PDF schedule |")
    md.append(f"| Footing thickness (depth) | {_mm(T)} | PDF schedule |")
    if _positive(cover):
        md.append(f"| Concrete cover | {_mm(cover)} | {spec.get('cover_source') or 'prompt/PDF'} |")
    else:
        md.append(f"| Concrete cover | {NONE_LABEL} | Not stated in prompt/PDF |")
    if column:
        md.append(
            f"| Column outline | {_mm(column.get('width_mm'))} (X) × {_mm(column.get('length_mm'))} (Y); "
            f"offset {_mm(column.get('offset_from_left_mm'))} from left, {_mm(column.get('offset_from_bottom_mm'))} from bottom | Existing drawing COL layer |"
        )
    else:
        md.append(f"| Column outline | {NONE_LABEL} | Not found in drawing |")
    md.append(f"| T.O.F | {tof if tof else 'Not found (optional)'} | {level.get('source') or 'drawing/prompt'} |")
    md.append(f"| Drawing reference | {drawing_info.get('found_label') or 'Not found'}"
              + (f"; scale factor {_fmt(drawing_info.get('drawing_scale'), 6)}" if drawing_info.get("drawing_scale") else "")
              + " | Existing drawing |")
    md.append("")
    md.append("## Reinforcement schedule for the detail")
    md.append("")
    md.append("| Mark | Position / direction | Dia (mm) | Spacing (mm) | Count | Clear span (mm) | Legs (mm) | Callout text | Status |")
    md.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in reinforcement:
        if row["status"] == "provided":
            derived_missing = any(
                row.get(k) is None for k in
                ("count", "clear_span_mm", "leg_mm", "callout_text")
            )
            status_text = "Provided from schedule (derived values pending missing cover/geometry)" if derived_missing else "Provided from schedule"
            callout = f"`{row['callout_text']}`" if row.get("callout_text") else "**MISSING**"
            md.append(
                f"| {row['tag']} | {row['title']} — {row['orientation']} | {_shown(row['dia_mm'])} | "
                f"{_shown(row['spacing_mm'])} | {_shown(row['count'])} | {_shown(row['clear_span_mm'])} | "
                f"{_shown(row['leg_mm'])} | {callout} | {status_text} |"
            )
        elif row["status"] == "confirmed_none":
            md.append(
                f"| {row['tag']} | {row['title']} — {row['orientation']} | — | — | — | — | — | No bars | "
                "Confirmed none (schedule cell marked N/A) |"
            )
        else:
            md.append(
                f"| {row['tag']} | {row['title']} — {row['orientation']} | {NONE_LABEL} | {NONE_LABEL} | "
                f"{NONE_LABEL} | {NONE_LABEL} | {NONE_LABEL} | {NONE_LABEL} | {row.get('missing_reason') or 'Missing'} |"
            )
    md.append("")
    md.append("## Standard layers to use (from `config.md`)")
    md.append("")
    md.append("| Object | Layer | Color / ACI | Linetype | Use |")
    md.append("| --- | --- | --- | --- | --- |")
    for l in layers:
        md.append(
            f"| {l['object']} | `{l['layer']}` | {l.get('color') or ''} / {l.get('aci') or ''} | "
            f"{l.get('linetype') or ''} | {l['use']} |"
        )
    md.append("")
    md.append("## Plan — step-by-step drawing instructions")
    md.append("")
    step_no = 0
    for step in plan_steps:
        if step.startswith("  - "):
            md.append(step)
        else:
            step_no += 1
            md.append(f"{step_no}. {step}")
    md.append("")
    md.append("## Section — step-by-step drawing instructions")
    md.append("")
    for i, step in enumerate(section_steps, 1):
        md.append(f"{i}. {step}")
    md.append("")
    md.append("## Derived rules / assumptions to verify")
    md.append("")
    for a in spec.get("assumptions") or []:
        md.append(f"- {a}")
    md.append("")
    md.append("## Final quality checklist")
    md.append("")
    for item in qa:
        md.append(f"- [ ] {item}")
    md.append("")
    md.append("> **Rule:** If any value above is missing or contradictory, stop and ask the engineer. Never fill in a guessed value or default.")
    md.append("")
    return "\n".join(md), brief


def save_manual_brief(work_dir, member, spec, readiness, drawing_info, layer_config,
                      pdf_path, drawing_path):
    """Write readiness.json, manual_brief.json and manual_brief.md under work_dir."""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "readiness.json").write_text(
        json.dumps(readiness, indent=2, default=str), encoding="utf-8"
    )
    md, brief = build_manual_drawing_brief(
        member, spec, readiness, drawing_info, layer_config, pdf_path, drawing_path
    )
    (work_dir / "manual_brief.md").write_text(md, encoding="utf-8")
    (work_dir / "manual_brief.json").write_text(
        json.dumps(brief, indent=2, default=str), encoding="utf-8"
    )
    return brief, md
