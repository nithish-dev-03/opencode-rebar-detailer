#!/usr/bin/env python3
"""Create or replace the grouped reinforcement detail template inside an existing DXF.

The drawing is edited in place. Only the generated ``REBAR_DETAIL_<member>``
block definition is created or replaced; no block reference (INSERT) is added
or moved, and all modelspace entities are left untouched. A backup is written
under .tmp/backups/.

Usage:
    python3 update_existing_reinforcement.py <drawing.dxf> --member F1 \
        --spec spec.json [--report report.json]
"""
import argparse
import json
import math
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

import ezdxf
from ezdxf.enums import TextEntityAlignment

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
OPENCODE_ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(OPENCODE_ROOT) not in sys.path:
    sys.path.insert(0, str(OPENCODE_ROOT))

from dxf_repair_service import compute_sha256  # noqa: E402
from engineering import (  # noqa: E402
    OutputMode,
    get_drafting_conventions,
    resolve_rule_set,
)
from geometry_matching_service import (  # noqa: E402
    MatchStatus,
    MatchingConfig,
    match_column_geometry,
    match_footing_geometry,
)
from layer_config import LayerResolver, load_layer_config  # noqa: E402


# --------------------------------------------------------------------------
# Member id helpers
# --------------------------------------------------------------------------
def norm_id(value):
    """Normalize member names: FT-1/F1 -> F1, COL-1/C1 -> C1, BM-1 -> B1, SL-1 -> S1, ST-1 -> ST-1."""
    s = re.sub(r"[\s_]+", "", str(value or "")).upper()
    if re.match(r"^ST-?\d+$", s):
        return "ST-" + re.sub(r"\D", "", s)
    m = re.match(r"^(FT|F)-?(\d+)$", s)
    if m:
        return "F" + m.group(2)
    m = re.match(r"^(COL|C)-?(\d+)$", s)
    if m:
        return "C" + m.group(2)
    m = re.match(r"^(BM|B)-?(\d+)$", s)
    if m:
        return "B" + m.group(2)
    m = re.match(r"^(SL|S)-?(\d+)$", s)
    if m:
        return "S" + m.group(2)
    return s


def member_id_from_prompt(prompt):
    patterns = [
        r"\b(ST-?\d+)\b",
        r"\b(FT-?\d+|F\d+)\b",
        r"\b(COL-?\d+|C\d+)\b",
        r"\b(BM-?\d+|B\d+)\b",
        r"\b(SL-?\d+|S\d+)\b",
    ]
    for pat in patterns:
        m = re.search(pat, prompt or "", re.I)
        if m:
            return norm_id(m.group(1))
    return None


# --------------------------------------------------------------------------
# Label / geometry discovery
# --------------------------------------------------------------------------
def clean_entity_text(e):
    if e.dxftype() == "MTEXT":
        try:
            s = e.plain_text()
        except Exception:
            s = e.text
    else:
        s = e.dxf.text
    for code in ("%%U", "%%u", "%%O", "%%o", "%%K", "%%k"):
        s = s.replace(code, "")
    return " ".join(str(s).split())


def token_present(text, member):
    return re.search(rf"(?<![A-Z0-9]){re.escape(member)}(?![0-9])", text, re.I) is not None


def _axis_rect_from_points(pts):
    """Return (x0,y0,x1,y1) if 4 points form an axis-aligned rectangle/quad, else None."""
    if len(pts) != 4:
        return None
    uniq = {(round(p[0], 6), round(p[1], 6)) for p in pts}
    if len(uniq) != 4:
        return None
    xs = sorted({p[0] for p in uniq})
    ys = sorted({p[1] for p in uniq})
    if len(xs) != 2 or len(ys) != 2:
        return None
    corners = {(x, y) for x in xs for y in ys}
    if not all(any(abs(c[0] - u[0]) <= 1e-4 and abs(c[1] - u[1]) <= 1e-4 for u in uniq) for c in corners):
        return None
    return xs[0], ys[0], xs[1], ys[1]


def _cluster_points(points, tol):
    """Cluster 2D endpoints within tol and return a map point -> node id."""
    grid = {}
    nodes = []
    mapping = {}

    def neighbors(cx, cy):
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                yield cx + dx, cy + dy

    for p in points:
        key = (int(round(p[0] / tol)), int(round(p[1] / tol)))
        found = None
        for k in neighbors(*key):
            if k in grid:
                nid = grid[k]
                q = nodes[nid]
                if math.hypot(q[0] - p[0], q[1] - p[1]) <= tol:
                    found = nid
                    break
        if found is None:
            found = len(nodes)
            nodes.append((p[0], p[1]))
            grid[key] = found
        mapping[p] = found
    return mapping, nodes


def _rects_from_lines(lines, tol):
    """Find 4-line closed axis-aligned rectangles. lines: [(x1,y1,x2,y2,source)]."""
    if not lines:
        return []
    endpoints = []
    for x1, y1, x2, y2, _ in lines:
        endpoints.append((x1, y1))
        endpoints.append((x2, y2))
    mapping, nodes = _cluster_points(endpoints, tol)
    adj = {i: set() for i in range(len(nodes))}
    for x1, y1, x2, y2, _ in lines:
        a, b = mapping[(x1, y1)], mapping[(x2, y2)]
        if a != b:
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)
    rects = []
    seen = set()
    for a in list(adj):
        for b in adj[a]:
            if b <= a:
                continue
            for c in adj[b]:
                if c in (a, b):
                    continue
                for d in adj[c]:
                    if d in (a, b, c):
                        continue
                    if a not in adj[d]:
                        continue
                    key = frozenset((a, b, c, d))
                    if key in seen or len(key) != 4:
                        continue
                    seen.add(key)
                    pts = [nodes[a], nodes[b], nodes[c], nodes[d]]
                    rect = _axis_rect_from_points(pts)
                    if rect:
                        rects.append(rect)
    return rects


def _collect_geometry_index(msp):
    lines, polys = [], []
    for e in msp:
        t = e.dxftype()
        if t == "LINE":
            try:
                lines.append((e.dxf.layer, e.dxf.start.x, e.dxf.start.y, e.dxf.end.x, e.dxf.end.y))
            except Exception:
                continue
        elif t == "LWPOLYLINE":
            try:
                pts = [(float(p[0]), float(p[1])) for p in e.get_points("xy")]
                if len(pts) >= 3:
                    polys.append((e.dxf.layer, pts, bool(e.closed)))
            except Exception:
                continue
    return lines, polys


def _candidate_rects_near(label_x, label_y, radius, lines, polys, dims):
    rects = []
    maxdim = max(dims) if dims else radius / 4.0
    tol = max(1e-6, radius / 5000.0)
    win = (label_x - radius, label_y - radius, label_x + radius, label_y + radius)

    def in_win(x, y):
        return win[0] <= x <= win[2] and win[1] <= y <= win[3]

    # Closed polylines with 4 corners
    for layer, pts, closed in polys:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        if max(xs) < win[0] or min(xs) > win[2] or max(ys) < win[1] or min(ys) > win[3]:
            continue
        if closed and len(pts) == 4:
            rect = _axis_rect_from_points(pts)
            if rect:
                w, h = rect[2] - rect[0], rect[3] - rect[1]
                if w > tol and h > tol and max(w, h) <= radius * 2:
                    rects.append({"rect": rect, "layer": layer, "source": "polyline"})

    # Closed 4-line loops grouped by layer
    by_layer = {}
    for layer, x1, y1, x2, y2 in lines:
        if not (in_win(x1, y1) and in_win(x2, y2)):
            continue
        if abs(x1 - x2) > radius * 2 or abs(y1 - y2) > radius * 2:
            continue
        by_layer.setdefault(layer, []).append((x1, y1, x2, y2, layer))
    for layer, lns in by_layer.items():
        # keep search bounded on very dense layers
        if len(lns) > 400:
            dist = sorted(lns, key=lambda l: abs((l[0] + l[2]) / 2 - label_x) + abs((l[1] + l[3]) / 2 - label_y))[:400]
            lns = dist
        for rect in _rects_from_lines(lns, tol):
            w, h = rect[2] - rect[0], rect[3] - rect[1]
            if w <= tol or h <= tol or max(w, h) > radius * 2:
                continue
            rects.append({"rect": rect, "layer": layer, "source": "line-loop"})
    return rects


def _rect_contains(rect, x, y, pad=0.0):
    return rect[0] - pad <= x <= rect[2] + pad and rect[1] - pad <= y <= rect[3] + pad


def _label_priority(layer):
    return bool(re.search(r"FNDN|FND|FOUND|FOOT|FTG|COL|STR", layer or "", re.I))


def find_member_geometry(msp, member, dims=None, matching_config=None):
    """Find the plan label and footprint via geometry_matching_service.

    Preserves the legacy return dict shape while also attaching ``match_result``
    and refusing to silently select ambiguous or mismatched footprints.
    """
    result = match_footing_geometry(
        msp,
        member,
        expected_dims_mm=dims,
        config=matching_config or MatchingConfig(),
    )
    if result.status != MatchStatus.MATCHED.value:
        detail = "; ".join(result.warnings) if result.warnings else result.status
        raise RuntimeError(
            f"Geometry matching for '{result.member_id}' returned status {result.status}: {detail}"
        )
    ins = result.label_insert or [0.0, 0.0]
    return {
        "text": result.label_text,
        "label_layer": result.label_layer,
        "x": float(ins[0]),
        "y": float(ins[1]),
        "label_height": float(result.label_height or 0.0),
        "rect": list(result.rect or []),
        "corners": list(result.corners or []),
        "rotation_degrees": result.rotation_degrees,
        "layer": result.layer,
        "rect_source": result.geometry_type,
        "entity_handle": result.selected_entity_handle,
        "confidence": result.confidence,
        "score": round(result.confidence, 4),
        "dimension_validation": result.dimension_validation,
        "scale_estimate": result.scale_estimate,
        "match_result": result.to_dict(),
    }


# --------------------------------------------------------------------------
# Detail block drawing
# --------------------------------------------------------------------------
def _block_name_referenced_by_dimension(doc, geom_name):
    for blk in doc.blocks:
        if blk.name == geom_name:
            continue
        for ent in blk:
            if ent.dxftype() == "DIMENSION" and ent.dxf.get("geometry") == geom_name:
                return True
    for layout in doc.layouts:
        for ent in layout:
            if ent.dxftype() == "DIMENSION" and ent.dxf.get("geometry") == geom_name:
                return True
    return False


def clear_block(doc, name):
    if name in doc.blocks:
        block = doc.blocks.get(name)
        old_geom_blocks = []
        for e in list(block):
            if e.dxftype() == "DIMENSION":
                g = e.dxf.get("geometry")
                if g and g not in old_geom_blocks:
                    old_geom_blocks.append(g)
            block.delete_entity(e)
        # Drop the old anonymous dimension geometry blocks (e.g. *D1) if nothing else uses them
        for g in old_geom_blocks:
            if g in doc.blocks and not _block_name_referenced_by_dimension(doc, g):
                try:
                    doc.blocks.delete_block(g, safe=True)
                except Exception:
                    pass
        return block
    return doc.blocks.new(name=name)


def _style_name(doc, preferred=("RC", "ROMANS", "Standard")):
    names = {str(s.dxf.name).upper(): s.dxf.name for s in doc.styles}
    for name in preferred:
        if name.upper() in names:
            return names[name.upper()]
    return names.get("STANDARD", preferred[-1])


def add_text(target, layer, text, x, y, h, align=None, style=None, rotation=0.0):
    attribs = {"layer": layer}
    if style:
        attribs["style"] = style
    if rotation:
        attribs["rotation"] = rotation
    t = target.add_text(str(text), height=h, dxfattribs=attribs)
    if align is not None:
        t.set_placement((x, y), align=align)
    else:
        t.dxf.insert = (x, y)
    return t


def wrap_text(text, width=110):
    words, lines, cur = str(text).split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width and cur:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        lines.append(cur)
    return lines


def _fmt_num(v):
    try:
        v = float(v)
    except Exception:
        return str(v)
    return f"{v:.0f}" if abs(v - round(v)) < 1e-6 else f"{v:g}"


def _text_width_est(text, h):
    return len(str(text)) * h * 0.68


def find_column_rect(msp, footing_rect, footing_corners=None, matching_config=None):
    """Find the column outline inside the footing footprint via geometry_matching_service."""
    col_res = match_column_geometry(
        msp,
        footing_rect,
        footing_corners=footing_corners,
        config=matching_config or MatchingConfig(),
    )
    if col_res.status == MatchStatus.AMBIGUOUS.value:
        raise RuntimeError(
            "Multiple distinct column outlines found inside footing footprint; user clarification required."
        )
    if col_res.status != MatchStatus.MATCHED.value or not col_res.rect:
        return None
    return list(col_res.rect)


def find_level_info(msp, member, spec):
    """Extract existing T.O.F / thickness wording for this member from the drawing.

    Never fabricates a level: returns only what is found in the drawing or prompt.
    """
    info = {"tof": None, "thickness_note": None, "source": None}
    prompt_tof = spec.get("tof_prompt")
    if prompt_tof:
        info["tof"] = prompt_tof
        info["source"] = "user prompt"

    title_points = []
    for e in msp.query("TEXT MTEXT"):
        s = clean_entity_text(e)
        if re.search(rf"(?:SECTION|FOOTING)[\s-]*{re.escape(member)}(?:\b|[^0-9A-Z])", s, re.I):
            try:
                p = e.dxf.insert
                title_points.append((float(p.x), float(p.y)))
            except Exception:
                continue

    candidates = []

    def add_candidate(x, y, blob):
        mtof = re.search(r"T\.?O\.?F\.?\s*[:=]?\s*-?\d+(?:\.\d+)?\s*m?", blob, re.I)
        mthk = re.search(r"(\d+(?:\.\d+)?\s*mm\s*THK)", blob, re.I)
        if mtof or mthk:
            candidates.append({
                "x": x, "y": y,
                "tof": " ".join(mtof.group(0).split()) if mtof else None,
                "thickness_note": " ".join(mthk.group(1).split()) if mthk else None,
            })

    for e in msp.query("INSERT"):
        try:
            p = e.dxf.insert
            attrs = " ".join(str(a.dxf.text) for a in e.attribs)
            if attrs:
                add_candidate(float(p.x), float(p.y), attrs)
        except Exception:
            continue
    for e in msp.query("TEXT MTEXT"):
        try:
            s = clean_entity_text(e)
            if re.search(r"T\.?O\.?F|THK", s, re.I):
                p = e.dxf.insert
                add_candidate(float(p.x), float(p.y), s)
        except Exception:
            continue

    if title_points and candidates:
        best = None
        for c in candidates:
            dist = min(math.hypot(c["x"] - tx, c["y"] - ty) for tx, ty in title_points)
            if best is None or dist < best[0]:
                best = (dist, c)
        if best and best[0] <= 12000.0:
            c = best[1]
            if not info["tof"] and c.get("tof"):
                info["tof"] = c["tof"]
                info["source"] = "existing drawing"
            if c.get("thickness_note"):
                info["thickness_note"] = c["thickness_note"]
    return info


def _draw_dot(block, layer, center, radius):
    """Filled rebar dot (solid hatch circle) so plan/section bars read like the reference."""
    try:
        hatch = block.add_hatch(color=256, dxfattribs={"layer": layer})
        ep = hatch.paths.add_edge_path()
        ep.add_arc(center=center, radius=radius, start_angle=0.0, end_angle=360.0, ccw=True)
        hatch.set_solid_fill(color=256)
    except Exception:
        block.add_circle(center, radius, dxfattribs={"layer": layer})


def _draw_plan_bar(block, layer, orient, pos, cover, span, cross, dim_span, dot_r, hook_min_mm=80.0):
    hook = max(float(hook_min_mm), 0.10 * dim_span)
    pts = []
    if orient == "v":
        a, b = (pos, cover), (pos, cross - cover)
        pts.append(((a[0] - hook / 2.0, cover), (a[0] + hook / 2.0, cover)))
        pts.append(((a[0] - hook / 2.0, cross - cover), (a[0] + hook / 2.0, cross - cover)))
        dots = [(a[0], cover), (a[0], cross - cover)]
    else:
        a, b = (cover, pos), (cross - cover, pos)
        pts.append(((cover, pos - hook / 2.0), (cover, pos + hook / 2.0)))
        pts.append(((cross - cover, pos - hook / 2.0), (cross - cover, pos + hook / 2.0)))
        dots = [(cover, pos), (cross - cover, pos)]
    block.add_line(a, b, dxfattribs={"layer": layer})
    for p, q in pts:
        block.add_line(p, q, dxfattribs={"layer": layer})
    for d in dots:
        _draw_dot(block, layer, d, dot_r)


def _draw_bar_shape(block, x0, y0, bar, layers, h, body_style):
    """Compact U-bar shape sketch matching the reference callout style.

    The U is drawn as a simple polyline with the clear span below and the two
    leg values rotated either side (e.g. 1350 below, 250 left, (250) right).
    """
    l_bar, l_body = layers["bar"], layers["body"]
    if bar.get("clear_span_mm") is None or bar.get("leg_mm") is None:
        raise RuntimeError(
            f"Bar {bar.get('tag') or bar.get('mark')} is missing clear span or leg length; "
            "confirm schedule geometry/cover before drawing."
        )
    clear = float(bar["clear_span_mm"])
    leg = float(bar["leg_mm"])
    sw = 1.9 * h
    sh = 1.5 * h
    block.add_lwpolyline([(x0, y0 + sh), (x0, y0), (x0 + sw, y0), (x0 + sw, y0 + sh)],
                         dxfattribs={"layer": l_bar})
    hs = max(24.0, 0.60 * h)
    # clear-span value directly under the U
    add_text(block, l_body, _fmt_num(clear), x0 + sw / 2.0, y0 - 0.15 * h, hs,
             align=TextEntityAlignment.TOP_CENTER, style=body_style)
    # leg values rotated either side of the U legs
    add_text(block, l_body, _fmt_num(leg), x0 - 0.58 * h, y0 + sh / 2.0, hs,
             align=TextEntityAlignment.MIDDLE_CENTER, style=body_style, rotation=90.0)
    add_text(block, l_body, "(" + _fmt_num(leg) + ")", x0 + sw + 0.58 * h, y0 + sh / 2.0, hs,
             align=TextEntityAlignment.MIDDLE_CENTER, style=body_style, rotation=90.0)


def _leader_arrow(block, layer, tip, base1, base2):
    try:
        block.add_solid([tip, base1, base2, base2], dxfattribs={"layer": layer})
    except Exception:
        block.add_lwpolyline([tip, base1, base2], close=True, dxfattribs={"layer": layer})


def _draw_plan_callout(block, bar, anchor, text_x, text_y, side, layers, h, body_style):
    """Draw bar callout text + underlined leader + compact U-bar shape sketch.

    side: 'top' (leader rises from anchor then underlines the text), 'right'
    (leader runs from anchor under the text), or 'left' (simple leader).
    """
    l_leader, l_body = layers["leader"], layers["body"]
    text = _bar_callout_text(bar)
    add_text(block, l_body, text, text_x, text_y, h, align=TextEntityAlignment.LEFT, style=body_style)
    text_w = _text_width_est(text, h)
    if side == "top":
        y_line = text_y - 0.15 * h
        block.add_lwpolyline([(anchor[0], anchor[1]), (anchor[0], y_line),
                              (text_x + text_w + 0.15 * h, y_line)],
                             dxfattribs={"layer": l_leader})
        _leader_arrow(block, l_leader, (anchor[0], anchor[1] + 0.05 * h),
                      (anchor[0] - 0.30 * h, anchor[1] + 1.0 * h),
                      (anchor[0] + 0.30 * h, anchor[1] + 1.0 * h))
        if bar.get("clear_span_mm"):
            sketch_x = text_x + text_w + 2.0 * h
            _draw_bar_shape(block, sketch_x, text_y - 0.15 * h, bar, layers, h, body_style)
    elif side == "right":
        y_line = text_y - 0.15 * h
        block.add_lwpolyline([(anchor[0], anchor[1]), (anchor[0], y_line),
                              (text_x + text_w + 0.15 * h, y_line)],
                             dxfattribs={"layer": l_leader})
        _leader_arrow(block, l_leader, (anchor[0] - 0.05 * h, anchor[1]),
                      (anchor[0] - 1.0 * h, anchor[1] + 0.30 * h),
                      (anchor[0] - 1.0 * h, anchor[1] - 0.30 * h))
        if bar.get("clear_span_mm"):
            sketch_x = text_x + text_w + 2.0 * h
            _draw_bar_shape(block, sketch_x, text_y - 0.15 * h, bar, layers, h, body_style)
    elif side == "left":
        block.add_line(anchor, (text_x, text_y - 0.15 * h), dxfattribs={"layer": l_leader})
    return text


def _bar_callout_text(bar):
    if bar.get("dia_mm") is None or bar.get("spacing_mm") is None or bar.get("count") is None:
        raise RuntimeError(
            f"Bar {bar.get('tag') or bar.get('mark')} is missing diameter, spacing or bar count; "
            "confirm schedule data before drawing."
        )
    dia = _fmt_num(float(bar["dia_mm"]))
    spacing = _fmt_num(float(bar["spacing_mm"]))
    parts = [str(int(bar.get("count") or 0)), f"T{dia}"]
    if bar.get("bbs_mark"):
        parts.append(str(bar["bbs_mark"]))
    parts.append(spacing)
    return "-".join(parts) + " " + str(bar.get("tag") or bar.get("mark") or "")


def _add_linear_dim(block, doc, l_dim, p1, p2, base, angle, h, dimstyle, dim_override):
    dim = block.add_linear_dim(base=base, p1=p1, p2=p2, angle=angle,
                               dimstyle=dimstyle, override=dim_override,
                               dxfattribs={"layer": l_dim})
    dim.render()
    # Keep generated dimension linework on the mapped DIM layer (BYLAYER) instead of layer 0.
    try:
        ent = dim.dimension
        geom_name = ent.dxf.get("geometry")
        if geom_name and geom_name in doc.blocks:
            for e in doc.blocks.get(geom_name):
                if e.dxftype() == "LINE" and str(e.dxf.get("layer", "0")) == "0":
                    e.dxf.layer = l_dim
                    e.dxf.color = 256
                    if e.dxf.hasattr("linetype"):
                        e.dxf.linetype = "BYLAYER"
    except Exception:
        pass
    return dim


def _draw_bbs(block, x0, top_y, rows, layers, h, body_style):
    l_frame, l_text = layers["table"], layers["table_text"]
    row_h = 1.35 * h
    th = max(22.0, 0.44 * h)
    cols = [("Mark", 1.5 * h), ("Dia", 1.0 * h), ("Shape", 3.1 * h),
            ("Cut mm", 1.6 * h), ("Qty", 1.0 * h), ("Wt kg", 1.8 * h)]
    total_w = sum(cw for _, cw in cols)
    add_text(block, l_text, "BAR BENDING SCHEDULE", x0, top_y + 1.4 * h, h * 0.62,
             align=TextEntityAlignment.LEFT, style=body_style)
    table_top = top_y
    n_rows = len(rows) + 2
    table_bottom = table_top - row_h * n_rows
    block.add_lwpolyline([(x0, table_top), (x0 + total_w, table_top),
                          (x0 + total_w, table_bottom), (x0, table_bottom)],
                         close=True, dxfattribs={"layer": l_frame})
    xx = x0
    for _, cw in cols[:-1]:
        xx += cw
        block.add_line((xx, table_top), (xx, table_bottom), dxfattribs={"layer": l_frame})
    for i in range(1, n_rows):
        yy = table_top - i * row_h
        block.add_line((x0, yy), (x0 + total_w, yy), dxfattribs={"layer": l_frame})

    def cell_row(values, row_index):
        yc = table_top - (row_index + 0.5) * row_h
        xx = x0
        for (_, cw), val in zip(cols, values):
            add_text(block, l_text, val, xx + cw / 2.0, yc, th,
                     align=TextEntityAlignment.MIDDLE_CENTER, style=body_style)
            xx += cw

    cell_row(["Mark", "Dia", "Shape", "Cut mm", "Qty", "Wt kg"], 0)
    total_qty, total_wt = 0, 0.0
    for i, r in enumerate(rows, start=1):
        qty = int(r.get("count") or r.get("qty") or 0)
        wt = float(r.get("weight_kg", 0.0))
        total_qty += qty
        total_wt += wt
        cut_mm = float(r.get("length_mm", r.get("cut_length_mm", 0.0)))
        shape = r.get("shape_text") or ""
        cell_row([str(r.get("mark", "")), f"T{float(r['dia_mm']):.0f}", shape,
                  _fmt_num(cut_mm), str(qty), f"{wt:.2f}"], i)
    cell_row(["TOTAL", "", "", "", str(total_qty), f"{total_wt:.2f}"], len(rows) + 1)
    return table_bottom


def build_detail_block(doc, block_name, member, spec, resolver, scale, base_h,
                       col_rel=None, level_info=None):
    """Build the diagram + dimensions detail block using ONLY layers mapped in config.md.

    Default content is the plan/section diagram and its dimensions/callouts (like the
    reference FOOTING-F1 detail). BBS, subtitle and notes are prompt-gated via
    spec['options'].
    """
    block = clear_block(doc, block_name)
    geo = spec["geometry"]
    W = float(geo["width_mm"]) * scale
    L = float(geo["length_mm"]) * scale
    T = float(geo["thickness_mm"]) * scale
    if spec.get("cover_mm") is None:
        raise RuntimeError("Concrete cover is missing; confirm cover before drawing the detail template.")
    cover_mm = float(spec["cover_mm"])
    cover = cover_mm * scale
    h = base_h * 0.5               # body/label height (62.5 for the 1:25 sheet details)
    title_h = base_h * 1.0         # 5.0 mm title at 1:25 = 125
    options = spec.get("options") or {}
    include_bbs = bool(options.get("include_bbs"))
    include_notes = bool(options.get("include_notes"))
    include_section = bool(options.get("include_section", True))
    body_style = _style_name(doc, ("ROMANS", "Standard"))
    title_style = _style_name(doc, ("RC", "ROMANS", "Standard"))
    dimstyle = "RAKMET" if any(str(d.dxf.name).upper() == "RAKMET" for d in doc.dimstyles) else (
        "Standard" if any(str(d.dxf.name).upper() == "STANDARD" for d in doc.dimstyles) else "Standard")
    dim_override = {
        "dimscale": h / 2.5, "dimtxt": 2.5, "dimasz": 2.0, "dimexo": 1.0, "dimexe": 1.0,
        "dimgap": 1.0, "dimtad": 1, "dimdec": 0, "dimzin": 1, "dimtofl": 1, "dimtix": 1,
        "dimclrd": 1, "dimclre": 1, "dimclrt": 2, "dimtxsty": body_style,
    }

    # Resolve every drawn object through config.md (no ad-hoc layer creation).
    layers = {
        "conc": resolver.layer_for("concrete_outline"),
        "cover": resolver.layer_for("cover"),
        "bar": resolver.layer_for("scheduled_rebar"),
        "leader": resolver.layer_for("leader"),
        "title": resolver.layer_for("title_text"),
        "body": resolver.layer_for("body_text"),
        "dim": resolver.layer_for("dimension"),
        "scale": resolver.layer_for("scale_text"),
        "section": resolver.layer_for("section_mark"),
        "elev": resolver.layer_for("elevation_mark"),
        "hatch": resolver.layer_for("concrete_hatch"),
    }
    l_conc, l_cover, l_bar = layers["conc"], layers["cover"], layers["bar"]
    l_leader, l_title, l_body = layers["leader"], layers["title"], layers["body"]
    l_dim, l_scale, l_section, l_elev, l_hatch = (
        layers["dim"], layers["scale"], layers["section"], layers["elev"], layers["hatch"])

    # ---------------- PLAN ----------------
    block.add_lwpolyline([(0, 0), (W, 0), (W, L), (0, L)], close=True,
                         dxfattribs={"layer": l_conc})
    block.add_lwpolyline([(cover, cover), (W - cover, cover), (W - cover, L - cover),
                          (cover, L - cover)], close=True, dxfattribs={"layer": l_cover})

    # Column rectangle must come from the existing drawing (never a fabricated default).
    if not col_rel:
        raise RuntimeError(
            "Column outline inside the footing was not found in the supplied drawing; "
            "define/draw the column on a COL layer (e.g. S-COLS) or confirm column geometry before building the template."
        )
    cx0, cy0, cx1, cy1 = col_rel
    col_pts = [(cx0, cy0), (cx1, cy0), (cx1, cy1), (cx0, cy1)]
    block.add_lwpolyline(col_pts, close=True, dxfattribs={"layer": l_conc})
    try:
        hatch = block.add_hatch(color=8, dxfattribs={"layer": l_hatch})
        hatch.set_solid_fill(color=8)
        hatch.paths.add_polyline_path(col_pts, is_closed=True)
    except Exception:
        pass

    # Drafting conventions loaded from the versioned engineering rule set (not hardcoded inline).
    conv_dict = spec.get("drafting_conventions")
    if conv_dict is None:
        conv_dict = get_drafting_conventions(resolve_rule_set()).to_dict()
    pos_b_long = float(conv_dict["plan_bottom_long_pos_ratio"])
    pos_b_short = float(conv_dict["plan_bottom_short_pos_ratio"])
    pos_t_long = float(conv_dict["plan_top_long_pos_ratio"])
    pos_t_short = float(conv_dict["plan_top_short_pos_ratio"])
    hook_min_mm = float(conv_dict["hook_display_min_mm"])
    stub_ratio = float(conv_dict["section_col_stub_ratio"])
    dot_min_mm = float(conv_dict["plan_dot_radius_min_mm"])
    scale_denom = int(conv_dict["detail_scale_denom"])
    scale_label = f"SCALE 1:{scale_denom}"

    # Representative plan bars (schematic, as on the target sheet), not a full grid.
    rep_x = pos_b_long * W
    rep_y = pos_b_short * L
    dot_r = max(dot_min_mm * scale, 0.011 * W)
    bottom_long = spec.get("bottom_long")
    bottom_short = spec.get("bottom_short")
    top_long = spec.get("top_long")
    top_short = spec.get("top_short")
    if not (bottom_long or bottom_short):
        raise RuntimeError("Bottom reinforcement is missing; confirm the schedule before drawing the detail template.")
    if bottom_long:
        _draw_plan_bar(block, l_bar, "v", rep_x, cover, L, W, L, dot_r, hook_min_mm=hook_min_mm)
    if bottom_short:
        _draw_plan_bar(block, l_bar, "h", rep_y, cover, W, L, W, dot_r, hook_min_mm=hook_min_mm)
    if bottom_long and bottom_short:
        _draw_dot(block, l_bar, (rep_x, rep_y), dot_r * 1.15)
    if top_long:
        _draw_plan_bar(block, l_bar, "v", pos_t_long * W, cover, L, W, L, dot_r, hook_min_mm=hook_min_mm)
    if top_short:
        _draw_plan_bar(block, l_bar, "h", pos_t_short * L, cover, W, L, W, dot_r, hook_min_mm=hook_min_mm)

    # Plan dimensions -> DIM layer
    _add_linear_dim(block, doc, l_dim, (W / 2.0, 0), (W / 2.0, L), (-4.3 * h, L / 2.0), 90,
                    h, dimstyle, dim_override)
    _add_linear_dim(block, doc, l_dim, (0, 0), (W, 0), (W / 2.0, -4.3 * h), 0,
                    h, dimstyle, dim_override)

    # Section marks left/right of the plan
    mid_y = L / 2.0
    ly = mid_y - 0.75 * h
    for side in (-1, 1):
        if side < 0:
            x_tri = -3.5 * h
            block.add_lwpolyline([(x_tri - 0.55 * h, ly), (x_tri + 0.55 * h, ly), (x_tri, ly + 0.95 * h)],
                                 close=True, dxfattribs={"layer": l_section})
            add_text(block, l_body, member, x_tri + 0.9 * h, ly + 0.15 * h, h,
                     align=TextEntityAlignment.LEFT, style=body_style)
            block.add_line((x_tri - 0.9 * h, ly), (-0.6 * h, ly), dxfattribs={"layer": l_section})
        else:
            x_tri = W + 3.5 * h
            block.add_lwpolyline([(x_tri - 0.55 * h, ly), (x_tri + 0.55 * h, ly), (x_tri, ly + 0.95 * h)],
                                 close=True, dxfattribs={"layer": l_section})
            add_text(block, l_body, member, x_tri - 0.9 * h, ly + 0.15 * h, h,
                     align=TextEntityAlignment.RIGHT, style=body_style)
            block.add_line((W + 0.6 * h, ly), (x_tri + 0.9 * h, ly), dxfattribs={"layer": l_section})

    # Level note inside the plan (only real values extracted from drawing/prompt; no fabrication)
    level_info = level_info or {}
    tof_text = level_info.get("tof")
    thick_note = level_info.get("thickness_note") or f"{float(geo['thickness_mm']):.0f}mm THK"
    lvl_cx, lvl_cy = 0.30 * W, 0.13 * L
    lvl_r = 0.85 * h
    block.add_circle((lvl_cx, lvl_cy), lvl_r, dxfattribs={"layer": l_elev})
    block.add_line((lvl_cx - lvl_r, lvl_cy), (lvl_cx + lvl_r, lvl_cy), dxfattribs={"layer": l_elev})
    block.add_line((lvl_cx, lvl_cy - lvl_r), (lvl_cx, lvl_cy + lvl_r), dxfattribs={"layer": l_elev})
    lvl_tx = lvl_cx + lvl_r + 1.0 * h
    if tof_text:
        add_text(block, l_body, tof_text, lvl_tx, lvl_cy + 0.25 * h, h,
                 align=TextEntityAlignment.LEFT, style=body_style)
        add_text(block, l_body, thick_note, lvl_tx, lvl_cy - 1.10 * h, h,
                 align=TextEntityAlignment.LEFT, style=body_style)
    else:
        add_text(block, l_body, thick_note, lvl_tx, lvl_cy - 0.35 * h, h,
                 align=TextEntityAlignment.LEFT, style=body_style)

    # Plan bar callouts
    callout_y = L + 4.7 * h
    if bottom_long:
        anchor = (rep_x, L - cover)
        tx = max(0.26 * W, rep_x + 1.2 * h)
        _draw_plan_callout(block, bottom_long, anchor, tx, callout_y, "top", layers, h, body_style)
    if bottom_short:
        tx = W + 3.0 * h
        _draw_plan_callout(block, bottom_short, (W - cover, rep_y), tx, rep_y + 0.15 * h,
                           "right", layers, h, body_style)
    # Extra top-bar callouts (only when the schedule has top reinforcement)
    extra_right = [b for b in (top_short, top_long) if b]
    if extra_right:
        ey = 0.80 * L
        for bar in extra_right:
            # simple right-side callout (no overlapping sketches)
            text = _bar_callout_text(bar)
            tx = W + 3.0 * h
            y_line = ey - 0.15 * h
            add_text(block, l_body, text, tx, ey, h, align=TextEntityAlignment.LEFT, style=body_style)
            block.add_lwpolyline([(W - cover, ey - 0.55 * h), (W + 1.2 * h, ey - 0.55 * h),
                                  (W + 1.2 * h, y_line),
                                  (tx + _text_width_est(text, h) + 0.15 * h, y_line)],
                                 dxfattribs={"layer": l_leader})
            ey += 2.2 * h

    # Plan title + scale
    y_title = -6.6 * h
    add_text(block, l_title, f"%%UFOOTING-{member}", W / 2.0, y_title, title_h,
             align=TextEntityAlignment.MIDDLE_CENTER, style=title_style)
    y_scale = y_title - 2.0 * h
    add_text(block, l_scale, scale_label, W / 2.0, y_scale, h,
             align=TextEntityAlignment.MIDDLE_CENTER, style=title_style)

    # ---------------- SECTION (below plan) ----------------
    sy_top = -22.0 * h
    sy_bottom = sy_top - T
    if include_section:
        block.add_lwpolyline([(0, sy_top), (W, sy_top), (W, sy_bottom), (0, sy_bottom)],
                             close=True, dxfattribs={"layer": l_conc})
        cw = cx1 - cx0
        col_sx0 = max(cover, min(W - cover - cw, cx0))
        col_sx1 = col_sx0 + cw
        # Note: col_rel is already scaled by `scale` (fixes prior double-scaling bug).
        col_h = (cy1 - cy0)
        ch = max(2.5 * h, min(col_h * stub_ratio, 8.0 * h))
        block.add_lwpolyline([(col_sx0, sy_top), (col_sx0, sy_top + ch), (col_sx1, sy_top + ch),
                              (col_sx1, sy_top)], dxfattribs={"layer": l_conc})
        # Column width dimension above the column
        _add_linear_dim(block, doc, l_dim, (col_sx0, sy_top + ch), (col_sx1, sy_top + ch),
                        ((col_sx0 + col_sx1) / 2.0, sy_top + ch + 2.8 * h), 0, h, dimstyle, dim_override)
        # Footing thickness dimension (left)
        _add_linear_dim(block, doc, l_dim, (0, sy_top), (0, sy_bottom),
                        (-4.0 * h, (sy_top + sy_bottom) / 2.0), 90, h, dimstyle, dim_override)
        # Footing width dimension (below section callouts)
        _add_linear_dim(block, doc, l_dim, (0, sy_bottom), (W, sy_bottom),
                        (W / 2.0, sy_bottom - 5.6 * h), 0, h, dimstyle, dim_override)

        # Section bars: U-bar for bottom longitudinal bars + transverse bar dots
        _base_bar = bottom_long if (bottom_long or {}).get("dia_mm") is not None else bottom_short
        if not _base_bar or _base_bar.get("dia_mm") is None:
            raise RuntimeError("Bottom bar diameter is missing; confirm schedule before drawing the section.")
        r_bar = max(3.0, float(_base_bar["dia_mm"]) * 0.5 * scale)
        u_bar = bottom_long or bottom_short
        y_b = sy_bottom + cover + r_bar
        if u_bar:
            leg_top = sy_top - cover - r_bar
            block.add_lwpolyline([(cover, leg_top), (cover, y_b), (W - cover, y_b),
                                  (W - cover, leg_top)], dxfattribs={"layer": l_bar})
        dots_bar = bottom_short if bottom_long else None
        if dots_bar:
            if dots_bar.get("count") is None:
                raise RuntimeError(
                    f"Bar {dots_bar.get('tag') or dots_bar.get('mark')} is missing calculated count; "
                    "cannot draw transverse bar dots without validated engineering data."
                )
            n = max(2, int(dots_bar["count"]))
            xs = [cover + r_bar + i * (W - 2 * (cover + r_bar)) / max(1, n - 1) for i in range(n)]
            y_dot = y_b + max(10.0 * scale, 1.2 * r_bar)
            for x in xs:
                _draw_dot(block, l_bar, (x, y_dot), max(4.0 * scale, 0.9 * r_bar))
        for top_bar in (top_long, top_short):
            if not top_bar:
                continue
            r_t = max(3.0, float(top_bar["dia_mm"]) * 0.5 * scale)
            y_t = sy_top - cover - r_t
            block.add_line((cover, y_t), (W - cover, y_t), dxfattribs={"layer": l_bar})
            leg_bot = sy_bottom + cover + r_t
            block.add_lwpolyline([(cover, leg_bot), (cover, y_t), (W - cover, y_t),
                                  (W - cover, leg_bot)], dxfattribs={"layer": l_bar})
            break

        # Section level marker (only if a T.O.F value is available)
        if tof_text:
            sx = W * 0.68
            tip = (sx, sy_top + 0.15 * h)
            _leader_arrow(block, l_elev, tip, (sx - 0.45 * h, sy_top + 1.1 * h),
                          (sx + 0.45 * h, sy_top + 1.1 * h))
            block.add_line((sx, sy_top + 0.9 * h), (sx + 7.2 * h, sy_top + 0.9 * h),
                           dxfattribs={"layer": l_elev})
            add_text(block, l_body, tof_text, sx + 0.3 * h, sy_top + 1.15 * h, h,
                     align=TextEntityAlignment.LEFT, style=body_style)

        # Cover annotation: dimension line across the cover with rotated text below the footing
        hc = max(24.0, 0.72 * h)
        cx_cov = W * 0.49
        y_cov_top = y_b - r_bar   # bar outer face = exactly cover above soffit
        block.add_line((cx_cov, sy_bottom), (cx_cov, y_cov_top), dxfattribs={"layer": l_body})
        for yy in (sy_bottom, y_cov_top):
            block.add_line((cx_cov - 0.25 * hc, yy), (cx_cov + 0.25 * hc, yy), dxfattribs={"layer": l_body})
        add_text(block, l_body, _fmt_num(cover_mm), cx_cov - 0.85 * hc, sy_bottom - 0.80 * h, hc,
                 align=TextEntityAlignment.MIDDLE_CENTER, style=body_style, rotation=90.0)
        add_text(block, l_body, "COVER", cx_cov + 0.85 * hc, sy_bottom - 0.95 * h, hc,
                 align=TextEntityAlignment.MIDDLE_CENTER, style=body_style, rotation=90.0)

        # Section bar callouts below the footing (underlined leaders, like the reference detail)
        sec_call_y = sy_bottom - 2.45 * h
        y_line_sec = sec_call_y - 0.15 * h
        if bottom_long:
            text = _bar_callout_text(bottom_long)
            tx = cover + 0.9 * h
            add_text(block, l_body, text, tx, sec_call_y, h, align=TextEntityAlignment.LEFT, style=body_style)
            anchor = (cover + 0.4 * h, y_b)
            block.add_lwpolyline([anchor, (anchor[0], y_line_sec),
                                  (tx + _text_width_est(text, h) + 0.15 * h, y_line_sec)],
                                 dxfattribs={"layer": l_leader})
            _leader_arrow(block, l_leader, (anchor[0], anchor[1] - 0.05 * h),
                          (anchor[0] - 0.30 * h, anchor[1] - 1.0 * h),
                          (anchor[0] + 0.30 * h, anchor[1] - 1.0 * h))
        if bottom_short:
            text = _bar_callout_text(bottom_short)
            tx = W - cover - 0.9 * h
            add_text(block, l_body, text, tx, sec_call_y, h, align=TextEntityAlignment.RIGHT, style=body_style)
            tx_left = tx - _text_width_est(text, h)
            anchor = (W - cover - 0.4 * h, y_b)
            block.add_lwpolyline([anchor, (anchor[0], y_line_sec),
                                  (tx_left - 0.15 * h, y_line_sec)],
                                 dxfattribs={"layer": l_leader})
            _leader_arrow(block, l_leader, (anchor[0], anchor[1] - 0.05 * h),
                          (anchor[0] - 0.30 * h, anchor[1] - 1.0 * h),
                          (anchor[0] + 0.30 * h, anchor[1] - 1.0 * h))

        sec_title_y = sy_bottom - 8.5 * h
        add_text(block, l_title, f"%%USECTION-{member}", W / 2.0, sec_title_y, title_h,
                 align=TextEntityAlignment.MIDDLE_CENTER, style=title_style)
        add_text(block, l_scale, scale_label, W / 2.0, sec_title_y - 2.0 * h, h,
                 align=TextEntityAlignment.MIDDLE_CENTER, style=title_style)
        extra_y = sec_title_y - 5.0 * h
    else:
        extra_y = y_scale - 3.0 * h

    # ---------------- OPTIONAL VERBOSE CONTENT (only when asked) ----------------
    if include_notes:
        cover_note = " (assumed - verify)" if spec.get("cover_assumed") else ""
        subtitle = (f"{float(geo['width_mm']):.0f} x {float(geo['length_mm']):.0f} x "
                    f"{float(geo['thickness_mm']):.0f} mm | cover {cover_mm:.0f} mm{cover_note}")
        add_text(block, l_body, subtitle, 0, extra_y, h * 0.62,
                 align=TextEntityAlignment.LEFT, style=body_style)
        extra_y -= 2.2 * h

    if include_bbs and spec.get("bbs"):
        layers["table"] = resolver.layer_for("schedule_frame")
        layers["table_text"] = resolver.layer_for("schedule_text")
        table_bottom = _draw_bbs(block, 0, extra_y, spec["bbs"], layers, h, body_style)
        extra_y = table_bottom - 2.2 * h

    if include_notes:
        notes = list(spec.get("assumptions") or []) + list(spec.get("notes") or [])
        if notes:
            add_text(block, l_body, "NOTES / ASSUMPTIONS:", 0, extra_y, h * 0.58,
                     align=TextEntityAlignment.LEFT, style=body_style)
            extra_y -= 1.25 * h
            width_chars = max(60, int((W + 6.0 * h) / max(1.0, h * 0.30)))
            for note in notes:
                for line in wrap_text(note, width_chars):
                    add_text(block, l_body, line, 0, extra_y, h * 0.45,
                             align=TextEntityAlignment.LEFT, style=body_style)
                    extra_y -= 0.9 * h
    return block


# --------------------------------------------------------------------------
# Main update
# --------------------------------------------------------------------------
def _snapshot_handles(msp):
    return {e.dxf.handle for e in msp if e.dxf.handle}


def update_drawing(
    drawing_path,
    member,
    spec,
    report_path=None,
    config_path=None,
    output_path=None,
    matching_config=None,
):
    drawing_path = Path(drawing_path).resolve()
    target_path = Path(output_path).resolve() if output_path else drawing_path
    member = norm_id(member)

    # Read the layer standard FIRST: nothing is drawn or updated unless config.md loads.
    layer_config, config_file = load_layer_config(config_path)

    source_sha256_before = compute_sha256(drawing_path)
    backup_dir = PROJECT_ROOT / ".tmp" / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / f"{drawing_path.stem}-{datetime.now().strftime('%Y%m%d-%H%M%S')}{drawing_path.suffix}"
    shutil.copy2(drawing_path, backup)

    doc = ezdxf.readfile(str(drawing_path))
    resolver = LayerResolver(doc, layer_config)
    msp = doc.modelspace()
    geo = spec.get("geometry", {})
    dims = (float(geo["width_mm"]), float(geo["length_mm"])) if geo.get("width_mm") and geo.get("length_mm") else None
    found = find_member_geometry(msp, member, dims, matching_config=matching_config)
    rect = found["rect"]
    scale_w = (rect[2] - rect[0]) / float(geo["width_mm"])
    scale_h = (rect[3] - rect[1]) / float(geo["length_mm"])
    scale = (scale_w + scale_h) / 2.0 if (scale_w > 0 and scale_h > 0) else 1.0

    block_name = f"REBAR_DETAIL_{member}"
    base_h = max(1e-6, found["label_height"] * 0.5)
    # Column geometry from the existing footing plan (S-COLS), relative to the footing footprint
    col_model = find_column_rect(
        msp, rect, footing_corners=found.get("corners"), matching_config=matching_config
    )
    col_rel = None
    if col_model:
        col_rel = [
            (col_model[0] - rect[0]) * scale, (col_model[1] - rect[1]) * scale,
            (col_model[2] - rect[0]) * scale, (col_model[3] - rect[1]) * scale,
        ]
    # T.O.F / thickness wording from the existing member section or prompt; never fabricated
    level_info = find_level_info(msp, member, spec)
    before = _snapshot_handles(msp)
    block = build_detail_block(doc, block_name, member, spec, resolver, scale, base_h,
                               col_rel=col_rel, level_info=level_info)
    if len(block) == 0:
        raise RuntimeError("Generated detail template block is empty.")
    block_entity_count = len(block)
    after = _snapshot_handles(msp)
    added_handles = sorted(after - before)
    removed_handles = sorted(before - after)

    # Remove only unused layers left by the old ad-hoc naming scheme.
    removed_layers = resolver.cleanup_legacy_layers()

    target_path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(target_path))

    # Validate saved file by re-opening and auditing
    check_doc = ezdxf.readfile(str(target_path))
    check_msp = check_doc.modelspace()
    auditor = check_doc.audit()
    checked_block = check_doc.blocks.get(block_name) if block_name in check_doc.blocks else None
    template_entity_count = len(checked_block) if checked_block is not None else 0
    audit_errors = len(auditor.errors)
    source_sha256_after = compute_sha256(drawing_path)

    output_mode = spec.get("output_mode") or OutputMode.PRELIMINARY.value
    report = {
        "drawing": str(drawing_path),
        "output_path": str(target_path),
        "source_modified": (source_sha256_after != source_sha256_before),
        "source_sha256": source_sha256_before,
        "output_sha256": compute_sha256(target_path),
        "member": member,
        "output_mode": output_mode,
        "requires_engineer_review": bool(spec.get("requires_engineer_review", True)),
        "found_label": found["text"],
        "label_layer": found["label_layer"],
        "label_height": round(found["label_height"], 3),
        "footing_rect": [round(v, 2) for v in rect],
        "footing_layer": found["layer"],
        "footing_source": found["rect_source"],
        "selected_geometry_handle": found.get("entity_handle"),
        "geometry_confidence": found.get("confidence"),
        "geometry_rotation_degrees": found.get("rotation_degrees", 0.0),
        "dimension_validation": found.get("dimension_validation"),
        "geometry_match": found.get("match_result"),
        "drawing_scale": round(scale, 6),
        "block": block_name,
        "template_only": True,
        "template_present_after_reload": template_entity_count > 0,
        "template_entity_count": template_entity_count,
        "block_entity_count": block_entity_count,
        "bbs_rows": len(spec.get("bbs", [])),
        "detail_options": dict(spec.get("options") or {}),
        "column_source": "drawing column outline (S-COLS/COL layer)" if col_model else None,
        "column_rect_relative": [round(v, 2) for v in col_rel] if col_rel else None,
        "level_info": level_info,
        "added_handles": added_handles,
        "removed_handles": removed_handles,
        "unchanged_entities": len(before),
        "modelspace_entities_after": len(check_msp),
        "audit_errors": audit_errors,
        "backup": str(backup),
        "output_bytes": target_path.stat().st_size,
        "layer_config": str(config_file),
        "layer_mapping": dict(sorted(resolver.used.items())),
        "layers_used": sorted(set(resolver.used.values())),
        "layers_created": list(resolver.created),
        "layers_removed": removed_layers,
        "layer_warnings": list(resolver.warnings),
    }
    if report_path:
        p = Path(report_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("drawing")
    ap.add_argument("--member", required=True)
    ap.add_argument("--spec", required=True)
    ap.add_argument("--output", default=None, help="Optional separate output DXF path")
    ap.add_argument("--report", default=None)
    ap.add_argument("--config", default=None, help="Path to layer config.md (default: project config.md)")
    args = ap.parse_args()
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    print(json.dumps(
        update_drawing(args.drawing, norm_id(args.member), spec, args.report, args.config, output_path=args.output),
        indent=2,
    ))


if __name__ == "__main__":
    main()
