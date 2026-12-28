#!/usr/bin/env python3
"""Explainable, ambiguity-aware CAD geometry matching for structural footings & columns.

Responsibilities are cleanly separated:
1. Member-label discovery (TEXT, MTEXT, INSERT attributes).
2. Candidate entity discovery (LWPOLYLINE, POLYLINE, 4-LINE loops, INSERT & nested blocks).
3. Geometry normalization (true oriented dimensions, rotation, orthogonality, polygon area).
4. Member-label association (point-in-polygon that works for rotated geometry).
5. Dimension extraction & tolerance validation against engineering schedule values.
6. Configurable weighted scoring (matching confidence — NOT engineering certification).
7. Ambiguity detection (minimum confidence & top-1 vs top-2 margin).
8. Structured, explainable result reporting.
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)


class MatchStatus(str, Enum):
    MATCHED = "MATCHED"
    AMBIGUOUS = "AMBIGUOUS"
    NO_MATCH = "NO_MATCH"
    DIMENSION_MISMATCH = "DIMENSION_MISMATCH"
    INVALID_GEOMETRY = "INVALID_GEOMETRY"


class DimensionValidationStatus(str, Enum):
    PASSED = "PASSED"
    MISMATCH = "MISMATCH"
    NOT_AVAILABLE = "NOT_AVAILABLE"


@dataclass
class ScoringWeights:
    """Configurable weights for footing candidate matching confidence."""
    label: float = 0.25
    layer: float = 0.15
    geometry: float = 0.15
    dimension: float = 0.20
    proximity: float = 0.10
    shape: float = 0.10
    transform: float = 0.05

    def normalized(self) -> dict[str, float]:
        raw = {
            "label": max(0.0, float(self.label)),
            "layer": max(0.0, float(self.layer)),
            "geometry": max(0.0, float(self.geometry)),
            "dimension": max(0.0, float(self.dimension)),
            "proximity": max(0.0, float(self.proximity)),
            "shape": max(0.0, float(self.shape)),
            "transform": max(0.0, float(self.transform)),
        }
        total = sum(raw.values())
        if total <= 0:
            raise ValueError("Scoring weights must sum to a positive number.")
        return {k: v / total for k, v in raw.items()}


@dataclass
class MatchingConfig:
    """Thresholds and rules governing candidate acceptance and ambiguity handling."""
    weights: ScoringWeights = field(default_factory=ScoringWeights)
    min_confidence: float = 0.65
    min_ambiguity_gap: float = 0.08
    dimension_tolerance_ratio: float = 0.05
    dimension_tolerance_mm: float = 25.0
    ortho_tolerance_deg: float = 2.0
    edge_ratio_tolerance: float = 0.03
    allow_rotated: bool = True
    max_block_depth: int = 4
    max_lines_per_layer: int = 1200
    search_radius_min: float = 4000.0
    search_radius_multiplier: float = 4.0
    structural_layer_regex: str = r"FNDN|FND|FOUND|FOOT|FTG|STR"
    column_layer_regex: str = r"COL"
    # Optional known drawing scale (drawing units per mm). When None, uniform
    # scale is checked via aspect ratio unless units match ~1:1 within range.
    expected_scale: float | None = None
    # Enforce absolute dimension check when scale is near 1.0 (mm drawing)
    enforce_absolute_dims: bool = True
    # Only consider scale=1.0 vs unit-scaled (e.g. 0.001 m/mm, 0.04 paper 1:25)
    allowed_scale_ratios: tuple[float, ...] = (1.0, 0.001, 0.1, 0.01)

    def to_dict(self) -> dict[str, Any]:
        return {
            "weights": self.weights.normalized(),
            "min_confidence": self.min_confidence,
            "min_ambiguity_gap": self.min_ambiguity_gap,
            "dimension_tolerance_ratio": self.dimension_tolerance_ratio,
            "dimension_tolerance_mm": self.dimension_tolerance_mm,
            "ortho_tolerance_deg": self.ortho_tolerance_deg,
            "edge_ratio_tolerance": self.edge_ratio_tolerance,
            "allow_rotated": self.allow_rotated,
            "max_block_depth": self.max_block_depth,
            "max_lines_per_layer": self.max_lines_per_layer,
            "allow_scale_check_ratio": self.expected_scale,
            "enforce_absolute_dims": self.enforce_absolute_dims,
        }


@dataclass
class CandidateResult:
    entity_handle: str | None
    geometry_type: str
    layer: str
    score: float
    factor_scores: dict[str, float]
    rotation_degrees: float
    corners: list[list[float]]
    aabb: list[float]
    detected_dimensions: dict[str, float]
    dimension_validation: str
    scale_estimate: float | None
    label_text: str | None
    label_layer: str | None
    label_height: float | None
    label_insert: list[float] | None
    block_chain: list[str]
    transform_valid: bool
    reasons: list[str]
    warnings: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GeometryMatchResult:
    status: str
    member_id: str
    selected_entity_handle: str | None = None
    confidence: float = 0.0
    geometry_type: str | None = None
    layer: str | None = None
    rotation_degrees: float = 0.0
    corners: list[list[float]] | None = None
    rect: list[float] | None = None
    detected_dimensions_mm: dict[str, float] | None = None
    scale_estimate: float | None = None
    dimension_validation: str = DimensionValidationStatus.NOT_AVAILABLE.value
    label_text: str | None = None
    label_layer: str | None = None
    label_height: float | None = None
    label_insert: list[float] | None = None
    candidate_count: int = 0
    candidates: list[dict[str, Any]] = field(default_factory=list)
    rejected_candidates: list[dict[str, Any]] = field(default_factory=list)
    matching_reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    requires_user_selection: bool = False
    requires_engineer_review: bool = True
    config_used: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ColumnMatchResult:
    status: str
    selected_entity_handle: str | None = None
    geometry_type: str | None = None
    layer: str | None = None
    rotation_degrees: float = 0.0
    corners: list[list[float]] | None = None
    rect: list[float] | None = None
    candidate_count: int = 0
    candidates: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    requires_user_selection: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# --------------------------------------------------------------------------
# Text & member helpers
# --------------------------------------------------------------------------
def _norm_member_id(value: str) -> str:
    s = re.sub(r"[\s_]+", "", str(value or "")).upper()
    if re.match(r"^ST-?\d+$", s):
        return "ST-" + re.sub(r"\D", "", s)
    for prefix, short in (("FT", "F"), ("F", "F"), ("COL", "C"), ("C", "C"), ("BM", "B"), ("B", "B"), ("SL", "S"), ("S", "S")):
        m = re.match(rf"^{prefix}-?(\d+)$", s)
        if m:
            return short + m.group(1)
    return s


def clean_entity_text(e: Any) -> str:
    if e.dxftype() == "MTEXT":
        try:
            s = e.plain_text()
        except Exception:
            s = getattr(e, "text", "")
    else:
        s = e.dxf.get("text", "")
    for code in ("%%U", "%%u", "%%O", "%%o", "%%K", "%%k"):
        s = str(s).replace(code, "")
    return " ".join(str(s).split())


def token_present(text: str, member: str) -> bool:
    return re.search(rf"(?<![A-Z0-9]){re.escape(member)}(?![0-9])", str(text), re.I) is not None


# --------------------------------------------------------------------------
# Geometry math helpers (works for rotated & transformed polygons)
# --------------------------------------------------------------------------
def _dedup_closing(pts: list[tuple[float, float]], tol: float = 1e-4) -> list[tuple[float, float]]:
    if len(pts) >= 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= tol:
        return pts[:-1]
    cleaned: list[tuple[float, float]] = []
    for p in pts:
        if not cleaned or math.hypot(p[0] - cleaned[-1][0], p[1] - cleaned[-1][1]) > tol:
            cleaned.append(p)
    if len(cleaned) >= 2 and math.hypot(cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]) <= tol:
        cleaned.pop()
    return cleaned


def _polygon_area(pts: list[tuple[float, float]]) -> float:
    n = len(pts)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def _polygon_centroid(pts: list[tuple[float, float]]) -> tuple[float, float]:
    area = _polygon_area(pts)
    if abs(area) < 1e-9:
        return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    cx = cy = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        cross = x1 * y2 - x2 * y1
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    return cx / (6.0 * area), cy / (6.0 * area)


def _point_in_polygon(x: float, y: float, pts: list[tuple[float, float]], pad: float = 0.0) -> bool:
    """Ray-casting point-in-polygon with optional boundary padding."""
    n = len(pts)
    if n < 3:
        return False
    # Check distance to edges first if pad > 0
    if pad > 0:
        for i in range(n):
            x1, y1 = pts[i]
            x2, y2 = pts[(i + 1) % n]
            dx, dy = x2 - x1, y2 - y1
            seg_len2 = dx * dx + dy * dy
            if seg_len2 <= 1e-12:
                if math.hypot(x - x1, y - y1) <= pad:
                    return True
            else:
                t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / seg_len2))
                px, py = x1 + t * dx, y1 + t * dy
                if math.hypot(x - px, y - py) <= pad:
                    return True
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _normalize_rect_angle(deg: float) -> float:
    """Normalize rectangle orientation to [0, 90) degrees."""
    a = deg % 180.0
    if a >= 90.0:
        a -= 90.0
    if abs(a - 90.0) < 1e-6:
        a = 0.0
    return round(a, 4)


def normalize_quad_geometry(
    raw_pts: list[tuple[float, float]],
    ortho_tol_deg: float = 2.0,
    edge_ratio_tol: float = 0.03,
) -> dict[str, Any] | None:
    """Analyze a candidate closed polygon; return normalized rectangle/quad info."""
    pts = _dedup_closing(raw_pts)
    if len(pts) != 4:
        return None
    area_signed = _polygon_area(pts)
    if abs(area_signed) < 1e-6:
        return None
    if area_signed < 0:
        pts = list(reversed(pts))

    edges: list[tuple[float, float]] = []
    lengths: list[float] = []
    for i in range(4):
        p1, p2 = pts[i], pts[(i + 1) % 4]
        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
        length = math.hypot(dx, dy)
        if length <= 1e-6:
            return None
        edges.append((dx, dy))
        lengths.append(length)

    max_ortho_err = 0.0
    for i in range(4):
        e1, e2 = edges[i], edges[(i + 1) % 4]
        l1, l2 = lengths[i], lengths[(i + 1) % 4]
        cos_a = max(-1.0, min(1.0, (e1[0] * e2[0] + e1[1] * e2[1]) / (l1 * l2)))
        angle_deg = math.degrees(math.acos(cos_a))
        err = abs(angle_deg - 90.0)
        if err > max_ortho_err:
            max_ortho_err = err

    opp1_err = abs(lengths[0] - lengths[2]) / max(lengths[0], lengths[2], 1e-9)
    opp2_err = abs(lengths[1] - lengths[3]) / max(lengths[1], lengths[3], 1e-9)
    is_rectangle = (max_ortho_err <= ortho_tol_deg) and (max(opp1_err, opp2_err) <= edge_ratio_tol)

    # True oriented edge dimensions (edge 0 vs edge 1), NOT axis-aligned bbox!
    dim_a = (lengths[0] + lengths[2]) / 2.0
    dim_b = (lengths[1] + lengths[3]) / 2.0
    raw_angle = math.degrees(math.atan2(edges[0][1], edges[0][0]))
    rot_deg = _normalize_rect_angle(raw_angle)

    # Compute local X (horizontal-most edge) vs Y (vertical-most edge) dimensions
    ang_mod = raw_angle % 180.0
    if 45.0 <= ang_mod <= 135.0:
        width_dir, length_dir = dim_b, dim_a
    else:
        width_dir, length_dir = dim_a, dim_b

    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    aabb = [min(xs), min(ys), max(xs), max(ys)]
    cx, cy = _polygon_centroid(pts)

    return {
        "corners": [[round(p[0], 4), round(p[1], 4)] for p in pts],
        "pts": pts,
        "aabb": aabb,
        "centroid": (cx, cy),
        "area": abs(area_signed),
        "dim_x": width_dir,
        "dim_y": length_dir,
        "min_dim": min(dim_a, dim_b),
        "max_dim": max(dim_a, dim_b),
        "rotation_degrees": rot_deg,
        "is_rotated": abs(rot_deg) > 0.5,
        "is_rectangle": is_rectangle,
        "max_ortho_err_deg": round(max_ortho_err, 4),
        "edge_ratio_err": round(max(opp1_err, opp2_err), 4),
    }


def _cluster_points(points: list[tuple[float, float]], tol: float) -> tuple[dict[tuple[float, float], int], list[tuple[float, float]]]:
    grid: dict[tuple[int, int], int] = {}
    nodes: list[tuple[float, float]] = []
    mapping: dict[tuple[float, float], int] = {}
    for p in points:
        key = (int(round(p[0] / tol)), int(round(p[1] / tol)))
        found = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                nk = (key[0] + dx, key[1] + dy)
                if nk in grid:
                    nid = grid[nk]
                    q = nodes[nid]
                    if math.hypot(q[0] - p[0], q[1] - p[1]) <= tol:
                        found = nid
                        break
            if found is not None:
                break
        if found is None:
            found = len(nodes)
            nodes.append(p)
            grid[key] = found
        mapping[p] = found
    return mapping, nodes


def _quads_from_lines(lines: list[dict[str, Any]], tol: float) -> list[dict[str, Any]]:
    """Find closed 4-edge loops (both axis-aligned AND rotated) from LINE entities."""
    if not lines:
        return []
    endpoints: list[tuple[float, float]] = []
    for ln in lines:
        endpoints.append(ln["p1"])
        endpoints.append(ln["p2"])
    mapping, nodes = _cluster_points(endpoints, tol)
    adj: dict[int, set[int]] = {i: set() for i in range(len(nodes))}
    edge_handles: dict[tuple[int, int], str | None] = {}
    for ln in lines:
        a, b = mapping[ln["p1"]], mapping[ln["p2"]]
        if a == b:
            continue
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
        edge_key = (min(a, b), max(a, b))
        edge_handles.setdefault(edge_key, ln.get("handle"))

    out: list[dict[str, Any]] = []
    seen: set[frozenset[int]] = set()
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
                    handles = [
                        edge_handles.get((min(u, v), max(u, v)))
                        for u, v in ((a, b), (b, c), (c, d), (d, a))
                    ]
                    first_handle = next((h for h in handles if h), None)
                    out.append({"pts": pts, "handle": first_handle, "edge_handles": handles})
    return out


# --------------------------------------------------------------------------
# Stage 1: Label discovery
# --------------------------------------------------------------------------
def discover_labels(msp: Any, member: str, structural_regex: str) -> list[dict[str, Any]]:
    """Find matching TEXT, MTEXT, and INSERT ATTRIB labels for ``member``."""
    norm_m = _norm_member_id(member)
    labels: list[dict[str, Any]] = []
    layer_re = re.compile(structural_regex, re.I)

    def _add(txt: str, x: float, y: float, h: float, layer: str, handle: str | None, source: str) -> None:
        if not token_present(txt, norm_m):
            return
        exact = re.fullmatch(re.escape(norm_m), txt, re.I) is not None
        labels.append({
            "text": txt,
            "x": x,
            "y": y,
            "height": h,
            "layer": layer,
            "handle": handle,
            "source": source,
            "exact": exact,
            "hint": bool(layer_re.search(layer or "")),
        })

    for e in msp.query("TEXT MTEXT"):
        try:
            txt = clean_entity_text(e)
            ins = e.dxf.insert
            h = float(e.dxf.height if e.dxftype() == "TEXT" else e.dxf.char_height)
            _add(txt, float(ins.x), float(ins.y), h, str(e.dxf.layer), e.dxf.get("handle"), e.dxftype())
        except Exception:
            continue

    for e in msp.query("INSERT"):
        try:
            attribs = getattr(e, "attribs", [])
            for att in attribs:
                txt = clean_entity_text(att)
                ins = att.dxf.insert
                h = float(att.dxf.get("height", 100.0))
                _add(txt, float(ins.x), float(ins.y), h, str(att.dxf.layer), att.dxf.get("handle") or e.dxf.get("handle"), "ATTRIB")
        except Exception:
            continue

    labels.sort(key=lambda l: (not l["hint"], not l["exact"]))
    return labels


# --------------------------------------------------------------------------
# Stage 2: Candidate geometry discovery (including INSERT & nested blocks)
# --------------------------------------------------------------------------
def _to_wcs_xy(entity: Any, x: float, y: float, z: float = 0.0) -> tuple[float, float, bool]:
    """Transform entity OCS coordinates to WCS XY when applicable."""
    try:
        ocs = entity.ocs()
        vec = ocs.to_wcs((x, y, z))
        return float(vec.x), float(vec.y), True
    except Exception:
        return float(x), float(y), False


def _iter_entity_primitives(
    entity: Any,
    max_depth: int,
    depth: int = 0,
    root_handle: str | None = None,
    block_chain: tuple[str, ...] = (),
    parent_layer: str | None = None,
):
    """Yield normalized primitive records from modelspace or nested INSERT blocks."""
    etype = entity.dxftype()
    own_handle = entity.dxf.get("handle") or root_handle
    own_layer = str(entity.dxf.get("layer", "0"))
    # Layer 0 inside blocks inherits parent INSERT's layer per AutoCAD convention
    effective_layer = parent_layer if (own_layer == "0" and parent_layer) else own_layer

    if etype == "INSERT":
        if depth >= max_depth:
            yield {
                "kind": "rejected",
                "handle": root_handle or own_handle,
                "dxftype": "INSERT",
                "layer": effective_layer,
                "block_chain": list(block_chain + (str(entity.dxf.get("name", "")),)),
                "reason": f"Nested block depth exceeded max_block_depth={max_depth}",
            }
            return
        bname = str(entity.dxf.get("name", ""))
        next_chain = block_chain + (bname,)
        try:
            for child in entity.virtual_entities():
                yield from _iter_entity_primitives(
                    child,
                    max_depth=max_depth,
                    depth=depth + 1,
                    root_handle=root_handle or own_handle,
                    block_chain=next_chain,
                    parent_layer=effective_layer,
                )
        except Exception as exc:
            yield {
                "kind": "rejected",
                "handle": root_handle or own_handle,
                "dxftype": "INSERT",
                "layer": effective_layer,
                "block_chain": list(next_chain),
                "reason": f"Failed to transform block reference '{bname}': {exc}",
            }
        return

    if etype == "LINE":
        try:
            s, t = entity.dxf.start, entity.dxf.end
            yield {
                "kind": "line",
                "handle": root_handle or own_handle,
                "layer": effective_layer,
                "p1": (float(s.x), float(s.y)),
                "p2": (float(t.x), float(t.y)),
                "block_chain": list(block_chain),
                "transform_valid": True,
                "dxftype": "INSERT->LINE" if block_chain else "LINE",
            }
        except Exception:
            yield {
                "kind": "rejected",
                "handle": root_handle or own_handle,
                "dxftype": "LINE",
                "layer": effective_layer,
                "block_chain": list(block_chain),
                "reason": "Could not read LINE endpoints",
            }
        return

    if etype == "LWPOLYLINE":
        try:
            raw_xy = [(float(p[0]), float(p[1])) for p in entity.get_points("xy")]
            pts: list[tuple[float, float]] = []
            tv = True
            for x, y in raw_xy:
                wx, wy, ok = _to_wcs_xy(entity, x, y, float(entity.dxf.get("elevation", 0.0)))
                pts.append((wx, wy))
                tv = tv and ok
            if len(pts) >= 2:
                closed = bool(entity.closed) or (
                    len(pts) >= 4 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 1e-3
                )
                yield {
                    "kind": "poly",
                    "handle": root_handle or own_handle,
                    "layer": effective_layer,
                    "pts": pts,
                    "closed": closed,
                    "block_chain": list(block_chain),
                    "transform_valid": tv,
                    "dxftype": "INSERT->LWPOLYLINE" if block_chain else "LWPOLYLINE",
                }
        except Exception as exc:
            yield {
                "kind": "rejected",
                "handle": root_handle or own_handle,
                "dxftype": "LWPOLYLINE",
                "layer": effective_layer,
                "block_chain": list(block_chain),
                "reason": f"Failed to read LWPOLYLINE vertices: {exc}",
            }
        return

    if etype == "POLYLINE":
        try:
            pts_3d = list(entity.points())
            pts = [(float(p.x), float(p.y)) for p in pts_3d]
            if len(pts) >= 2:
                closed = bool(entity.is_closed) or (
                    len(pts) >= 4 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 1e-3
                )
                yield {
                    "kind": "poly",
                    "handle": root_handle or own_handle,
                    "layer": effective_layer,
                    "pts": pts,
                    "closed": closed,
                    "block_chain": list(block_chain),
                    "transform_valid": True,
                    "dxftype": "INSERT->POLYLINE" if block_chain else "POLYLINE",
                }
        except Exception as exc:
            yield {
                "kind": "rejected",
                "handle": root_handle or own_handle,
                "dxftype": "POLYLINE",
                "layer": effective_layer,
                "block_chain": list(block_chain),
                "reason": f"Failed to read POLYLINE vertices: {exc}",
            }


def collect_primitives(msp: Any, config: MatchingConfig) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Collect lines, polylines, and rejected/unsupported transform records."""
    lines: list[dict[str, Any]] = []
    polys: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for entity in msp:
        etype = entity.dxftype()
        if etype not in {"LINE", "LWPOLYLINE", "POLYLINE", "INSERT"}:
            continue
        for rec in _iter_entity_primitives(entity, max_depth=config.max_block_depth):
            if rec["kind"] == "line":
                lines.append(rec)
            elif rec["kind"] == "poly":
                polys.append(rec)
            else:
                rejected.append(rec)
    return lines, polys, rejected


# --------------------------------------------------------------------------
# Stage 4 & 5: Dimension extraction & candidate scoring
# --------------------------------------------------------------------------
def _evaluate_dimensions(
    norm: dict[str, Any],
    expected_dims_mm: tuple[float, float] | None,
    config: MatchingConfig,
) -> tuple[float, str, float | None, list[str], list[str]]:
    """Compare true oriented dimensions against expected footing dimensions (W, L).

    Returns ``(score, validation_status, scale_estimate, reasons, warnings)``.
    """
    reasons: list[str] = []
    warnings: list[str] = []
    if not expected_dims_mm or expected_dims_mm[0] <= 0 or expected_dims_mm[1] <= 0:
        return 0.5, DimensionValidationStatus.NOT_AVAILABLE.value, None, reasons, warnings

    ew, el = float(expected_dims_mm[0]), float(expected_dims_mm[1])
    target_ratio = ew / el
    dx, dy = norm["dim_x"], norm["dim_y"]
    if dx <= 1e-9 or dy <= 1e-9:
        return 0.0, DimensionValidationStatus.MISMATCH.value, None, reasons, ["Detected dimensions are non-positive."]

    # Check both orientations (normal and 90-deg swapped) to support rotated footings
    best_orient = None
    for dw, dl, swapped in ((dx, dy, False), (dy, dx, True)):
        ratio = dw / dl
        ratio_err = abs(ratio - target_ratio) / max(target_ratio, 1e-9)
        sw = dw / ew
        sl = dl / el
        scale_avg = (sw + sl) / 2.0
        scale_diff = abs(sw - sl) / max(scale_avg, 1e-9)
        entry = (ratio_err, scale_diff, scale_avg, dw, dl, swapped)
        if best_orient is None or (ratio_err, scale_diff) < (best_orient[0], best_orient[1]):
            best_orient = entry

    ratio_err, scale_diff, scale_avg, dw, dl, swapped = best_orient  # type: ignore[misc]
    tol_r = config.dimension_tolerance_ratio

    # Reject wildly wrong absolute dimensions if drawing is expected to be ~1:1 mm (or known scale)
    if config.expected_scale is not None:
        ref_scale = float(config.expected_scale)
        abs_err_w = abs(dw - ew * ref_scale)
        abs_err_l = abs(dl - el * ref_scale)
        max_allow_w = max(config.dimension_tolerance_mm * ref_scale, tol_r * ew * ref_scale)
        max_allow_l = max(config.dimension_tolerance_mm * ref_scale, tol_r * el * ref_scale)
        if abs_err_w > max_allow_w or abs_err_l > max_allow_l:
            warnings.append(
                f"Dimension mismatch against expected scale {ref_scale:g}: "
                f"detected {dw:.1f}x{dl:.1f} vs expected {ew*ref_scale:.1f}x{el*ref_scale:.1f}."
            )
            return 0.0, DimensionValidationStatus.MISMATCH.value, round(scale_avg, 6), reasons, warnings
    elif config.enforce_absolute_dims:
        # Check if candidate matches one of the common uniform unit scales (e.g. mm=1.0, m=0.001, cm=0.1)
        scale_near_known = any(abs(scale_avg - s) / max(s, 1e-9) <= tol_r for s in config.allowed_scale_ratios)
        # If candidate is close to mm range (within 5x of expected) but NOT within tolerance, reject!
        if not scale_near_known and (0.2 <= scale_avg <= 5.0):
            warnings.append(
                f"Dimension mismatch: detected {dw:.1f}x{dl:.1f} vs expected schedule {ew:.1f}x{el:.1f} mm "
                f"(scale ratio {scale_avg:.3f} outside tolerance {tol_r*100:.1f}%)."
            )
            return 0.0, DimensionValidationStatus.MISMATCH.value, round(scale_avg, 6), reasons, warnings
        if not scale_near_known:
            warnings.append(
                f"Candidate scale ratio {scale_avg:.4f} does not match standard scales {config.allowed_scale_ratios}; verify drawing units."
            )

    if ratio_err > tol_r or scale_diff > tol_r:
        warnings.append(
            f"Aspect ratio mismatch: detected {dw:.1f}x{dl:.1f} (ratio {dw/dl:.3f}) "
            f"vs schedule {ew:.1f}x{el:.1f} mm (ratio {target_ratio:.3f})."
        )
        return max(0.0, 0.35 - ratio_err), DimensionValidationStatus.MISMATCH.value, round(scale_avg, 6), reasons, warnings

    dim_score = max(0.0, 1.0 - max(ratio_err, scale_diff) / max(tol_r, 1e-9) * 0.25)
    orient_note = " (90° orientation matched)" if swapped else ""
    reasons.append(f"Dimension agreement within {max(ratio_err, scale_diff)*100:.1f}%{orient_note}")
    return dim_score, DimensionValidationStatus.PASSED.value, round(scale_avg, 6), reasons, warnings


def _dedup_signature(norm: dict[str, Any], tol: float = 1.0) -> tuple[Any, ...]:
    pts = sorted((round(p[0] / tol), round(p[1] / tol)) for p in norm["pts"])
    return tuple(pts)


def _discover_candidates_for_label(
    label: dict[str, Any],
    radius: float,
    lines: list[dict[str, Any]],
    polys: list[dict[str, Any]],
    config: MatchingConfig,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    lx, ly = label["x"], label["y"]
    win = (lx - radius, ly - radius, lx + radius, ly + radius)
    tol = max(1e-3, radius / 5000.0)
    raw_cands: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    warnings: list[str] = []

    def in_win(x: float, y: float) -> bool:
        return win[0] <= x <= win[2] and win[1] <= y <= win[3]

    # Closed polylines (LWPOLYLINE / POLYLINE, including inside INSERTs)
    for rec in polys:
        pts = rec["pts"]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        if max(xs) < win[0] or min(xs) > win[2] or max(ys) < win[1] or min(ys) > win[3]:
            continue
        if not rec["closed"]:
            # Only note open polylines that actually come close to the label
            cx = sum(xs) / len(xs)
            cy = sum(ys) / len(ys)
            if math.hypot(cx - lx, cy - ly) <= radius * 0.5:
                rejected.append({
                    "entity_handle": rec["handle"],
                    "geometry_type": rec["dxftype"],
                    "layer": rec["layer"],
                    "reason": "Open polyline (not a closed footing boundary)",
                })
            continue
        norm = normalize_quad_geometry(pts, config.ortho_tolerance_deg, config.edge_ratio_tolerance)
        if norm is None:
            cx = sum(xs) / len(xs)
            cy = sum(ys) / len(ys)
            if math.hypot(cx - lx, cy - ly) <= radius * 0.5:
                rejected.append({
                    "entity_handle": rec["handle"],
                    "geometry_type": rec["dxftype"],
                    "layer": rec["layer"],
                    "reason": f"Closed polygon with {len(_dedup_closing(pts))} vertices is not a valid quadrilateral",
                })
            continue
        if norm["max_dim"] > radius * 2.0:
            continue
        if norm["is_rotated"] and not config.allow_rotated:
            rejected.append({
                "entity_handle": rec["handle"],
                "geometry_type": rec["dxftype"],
                "layer": rec["layer"],
                "rotation_degrees": norm["rotation_degrees"],
                "reason": "Rotated footing rejected because allow_rotated=False",
            })
            continue
        raw_cands.append({
            "handle": rec["handle"],
            "geometry_type": rec["dxftype"],
            "layer": rec["layer"],
            "block_chain": rec["block_chain"],
            "transform_valid": rec["transform_valid"],
            "norm": norm,
            "warnings": [],
        })

    # 4-LINE closed loops grouped by layer
    by_layer: dict[str, list[dict[str, Any]]] = {}
    for ln in lines:
        x1, y1 = ln["p1"]
        x2, y2 = ln["p2"]
        if not (in_win(x1, y1) and in_win(x2, y2)):
            continue
        if abs(x1 - x2) > radius * 2.0 or abs(y1 - y2) > radius * 2.0:
            continue
        by_layer.setdefault(ln["layer"], []).append(ln)

    for layer, lns in by_layer.items():
        if len(lns) > config.max_lines_per_layer:
            warnings.append(
                f"Layer '{layer}' had {len(lns)} lines near label '{label['text']}'; "
                f"inspected closest {config.max_lines_per_layer}."
            )
            lns = sorted(
                lns,
                key=lambda l: math.hypot((l["p1"][0] + l["p2"][0]) / 2.0 - lx, (l["p1"][1] + l["p2"][1]) / 2.0 - ly),
            )[: config.max_lines_per_layer]
        for loop in _quads_from_lines(lns, tol):
            norm = normalize_quad_geometry(loop["pts"], config.ortho_tolerance_deg, config.edge_ratio_tolerance)
            if norm is None or norm["max_dim"] > radius * 2.0:
                continue
            if norm["is_rotated"] and not config.allow_rotated:
                rejected.append({
                    "entity_handle": loop["handle"],
                    "geometry_type": "LINE_LOOP",
                    "layer": layer,
                    "rotation_degrees": norm["rotation_degrees"],
                    "reason": "Rotated 4-line loop rejected because allow_rotated=False",
                })
                continue
            raw_cands.append({
                "handle": loop["handle"],
                "geometry_type": "LINE_LOOP",
                "layer": layer,
                "block_chain": [],
                "transform_valid": True,
                "norm": norm,
                "warnings": [],
            })

    return raw_cands, rejected, warnings


# --------------------------------------------------------------------------
# Stage 6 & 7: Main footing matching entry point
# --------------------------------------------------------------------------
def match_footing_geometry(
    msp: Any,
    member: str,
    expected_dims_mm: tuple[float, float] | None = None,
    config: MatchingConfig | None = None,
) -> GeometryMatchResult:
    """Discover, score, validate, and select a footing footprint safely."""
    cfg = config or MatchingConfig()
    norm_m = _norm_member_id(member)
    weights = cfg.weights.normalized()
    layer_re = re.compile(cfg.structural_layer_regex, re.I)

    labels = discover_labels(msp, norm_m, cfg.structural_layer_regex)
    if not labels:
        return GeometryMatchResult(
            status=MatchStatus.NO_MATCH.value,
            member_id=norm_m,
            warnings=[f"No visible label for member '{norm_m}' was found in model space."],
            config_used=cfg.to_dict(),
        )

    lines, polys, transform_rejected = collect_primitives(msp, cfg)
    dmax = max(expected_dims_mm) if expected_dims_mm else 1500.0
    radius = max(cfg.search_radius_min, cfg.search_radius_multiplier * dmax)

    all_rejected: list[dict[str, Any]] = list(transform_rejected)
    all_warnings: list[str] = []
    scored_by_sig: dict[tuple[Any, ...], CandidateResult] = {}

    for lab in labels:
        cands, rej, warns = _discover_candidates_for_label(lab, radius, lines, polys, cfg)
        all_rejected.extend(rej)
        all_warnings.extend(warns)

        for cand in cands:
            norm = cand["norm"]
            pad = 0.05 * norm["max_dim"]
            contains = _point_in_polygon(lab["x"], lab["y"], norm["pts"], pad=pad)
            if not contains:
                continue

            reasons: list[str] = []
            c_warnings: list[str] = list(cand["warnings"])

            # 1. Label match score
            if lab["exact"] and lab["hint"]:
                label_score = 1.0
                reasons.append(f"Exact label '{lab['text']}' on structural layer '{lab['layer']}'")
            elif lab["exact"]:
                label_score = 0.80
                reasons.append(f"Exact label '{lab['text']}' on layer '{lab['layer']}'")
            elif lab["hint"]:
                label_score = 0.70
                reasons.append(f"Matching token in label '{lab['text']}' on structural layer '{lab['layer']}'")
            else:
                label_score = 0.50
                reasons.append(f"Matching token in label '{lab['text']}' on non-structural layer '{lab['layer']}'")

            # 2. Layer match score
            if layer_re.search(cand["layer"] or ""):
                layer_score = 1.0
                reasons.append(f"Geometry on structural layer '{cand['layer']}'")
            else:
                layer_score = 0.30
                c_warnings.append(f"Candidate layer '{cand['layer']}' does not match structural footing layer pattern.")

            # 3. Geometry validity score
            if norm["is_rectangle"]:
                geometry_score = 1.0
                reasons.append("Closed valid quadrilateral (rectangular within tolerance)")
            else:
                geometry_score = 0.45
                c_warnings.append(
                    f"Non-rectangular quad (ortho err {norm['max_ortho_err_deg']:.2f}°, edge err {norm['edge_ratio_err']*100:.1f}%)."
                )

            # 4. Dimension match score
            dim_score, dim_status, scale_est, dim_reasons, dim_warns = _evaluate_dimensions(
                norm, expected_dims_mm, cfg
            )
            reasons.extend(dim_reasons)
            c_warnings.extend(dim_warns)

            # 5. Proximity score (label near centroid of footing)
            cx, cy = norm["centroid"]
            dist = math.hypot(cx - lab["x"], cy - lab["y"])
            proximity_score = max(0.0, 1.0 - (dist / max(norm["max_dim"], 1e-6)))
            if proximity_score >= 0.6:
                reasons.append("Label spatially centered/close to candidate footprint")

            # 6. Shape plausibility (reasonable footing aspect ratio <= 4:1)
            aspect = norm["max_dim"] / max(norm["min_dim"], 1e-9)
            if aspect <= 2.5:
                shape_score = 1.0
            elif aspect <= 4.0:
                shape_score = 0.7
            else:
                shape_score = 0.3
                c_warnings.append(f"Unusual footing aspect ratio ({aspect:.2f}:1).")

            # 7. Transformation validity
            transform_score = 1.0 if cand["transform_valid"] else 0.4
            if not cand["transform_valid"]:
                c_warnings.append("Entity OCS/WCS transformation could not be fully verified.")
            if norm["is_rotated"]:
                reasons.append(f"Rotated footprint detected ({norm['rotation_degrees']:.2f}°)")

            factor_scores = {
                "label": round(label_score, 4),
                "layer": round(layer_score, 4),
                "geometry": round(geometry_score, 4),
                "dimension": round(dim_score, 4),
                "proximity": round(proximity_score, 4),
                "shape": round(shape_score, 4),
                "transform": round(transform_score, 4),
            }
            total = sum(factor_scores[k] * weights[k] for k in weights)
            total = round(total, 4)

            result = CandidateResult(
                entity_handle=cand["handle"],
                geometry_type=cand["geometry_type"],
                layer=cand["layer"],
                score=total,
                factor_scores=factor_scores,
                rotation_degrees=norm["rotation_degrees"],
                corners=norm["corners"],
                aabb=[round(v, 4) for v in norm["aabb"]],
                detected_dimensions={"width": round(norm["dim_x"], 2), "length": round(norm["dim_y"], 2)},
                dimension_validation=dim_status,
                scale_estimate=scale_est,
                label_text=lab["text"],
                label_layer=lab["layer"],
                label_height=round(lab["height"], 4),
                label_insert=[round(lab["x"], 4), round(lab["y"], 4)],
                block_chain=list(cand["block_chain"]),
                transform_valid=cand["transform_valid"],
                reasons=reasons,
                warnings=c_warnings,
            )

            sig = _dedup_signature(norm, tol=max(1.0, norm["max_dim"] * 0.005))
            prev = scored_by_sig.get(sig)
            if prev is None or result.score > prev.score:
                scored_by_sig[sig] = result

    ranked = sorted(scored_by_sig.values(), key=lambda c: c.score, reverse=True)
    unique_warnings = list(dict.fromkeys(all_warnings))

    if not ranked:
        return GeometryMatchResult(
            status=MatchStatus.NO_MATCH.value,
            member_id=norm_m,
            candidate_count=0,
            rejected_candidates=all_rejected[:25],
            warnings=unique_warnings + [
                f"Found label(s) for '{norm_m}' but no valid closed footing outline containing the label."
            ],
            config_used=cfg.to_dict(),
        )

    best = ranked[0]

    # Check top-1 vs top-2 ambiguity
    if len(ranked) >= 2:
        second = ranked[1]
        gap = best.score - second.score
        if gap < cfg.min_ambiguity_gap and second.score >= cfg.min_confidence * 0.85:
            return GeometryMatchResult(
                status=MatchStatus.AMBIGUOUS.value,
                member_id=norm_m,
                confidence=best.score,
                candidate_count=len(ranked),
                candidates=[c.to_dict() for c in ranked[:5]],
                rejected_candidates=all_rejected[:25],
                matching_reasons=best.reasons,
                warnings=unique_warnings + [
                    f"Ambiguous footing match for '{norm_m}': top candidate ({best.entity_handle}, "
                    f"score={best.score:.3f}) and second candidate ({second.entity_handle}, "
                    f"score={second.score:.3f}) differ by {gap:.3f} < required {cfg.min_ambiguity_gap:.3f}."
                ],
                requires_user_selection=True,
                config_used=cfg.to_dict(),
            )

    # Check dimension mismatch before accepting
    if best.dimension_validation == DimensionValidationStatus.MISMATCH.value:
        return GeometryMatchResult(
            status=MatchStatus.DIMENSION_MISMATCH.value,
            member_id=norm_m,
            selected_entity_handle=best.entity_handle,
            confidence=best.score,
            geometry_type=best.geometry_type,
            layer=best.layer,
            rotation_degrees=best.rotation_degrees,
            corners=best.corners,
            rect=best.aabb,
            detected_dimensions_mm=best.detected_dimensions,
            scale_estimate=best.scale_estimate,
            dimension_validation=best.dimension_validation,
            label_text=best.label_text,
            label_layer=best.label_layer,
            label_height=best.label_height,
            label_insert=best.label_insert,
            candidate_count=len(ranked),
            candidates=[c.to_dict() for c in ranked[:5]],
            rejected_candidates=all_rejected[:25],
            matching_reasons=best.reasons,
            warnings=unique_warnings + best.warnings,
            requires_user_selection=True,
            config_used=cfg.to_dict(),
        )

    # Minimum confidence gate
    if best.score < cfg.min_confidence:
        return GeometryMatchResult(
            status=MatchStatus.NO_MATCH.value,
            member_id=norm_m,
            confidence=best.score,
            candidate_count=len(ranked),
            candidates=[c.to_dict() for c in ranked[:5]],
            rejected_candidates=all_rejected[:25],
            matching_reasons=best.reasons,
            warnings=unique_warnings + best.warnings + [
                f"Best candidate score {best.score:.3f} is below min_confidence {cfg.min_confidence:.3f}."
            ],
            requires_user_selection=True,
            config_used=cfg.to_dict(),
        )

    logger.info(
        "Geometry matched: member=%s handle=%s type=%s confidence=%.3f rot=%.2f° dim_val=%s candidates=%d",
        norm_m, best.entity_handle, best.geometry_type, best.score,
        best.rotation_degrees, best.dimension_validation, len(ranked),
    )
    return GeometryMatchResult(
        status=MatchStatus.MATCHED.value,
        member_id=norm_m,
        selected_entity_handle=best.entity_handle,
        confidence=best.score,
        geometry_type=best.geometry_type,
        layer=best.layer,
        rotation_degrees=best.rotation_degrees,
        corners=best.corners,
        rect=best.aabb,
        detected_dimensions_mm=best.detected_dimensions,
        scale_estimate=best.scale_estimate,
        dimension_validation=best.dimension_validation,
        label_text=best.label_text,
        label_layer=best.label_layer,
        label_height=best.label_height,
        label_insert=best.label_insert,
        candidate_count=len(ranked),
        candidates=[c.to_dict() for c in ranked[:5]],
        rejected_candidates=all_rejected[:25],
        matching_reasons=best.reasons,
        warnings=unique_warnings + best.warnings,
        requires_user_selection=False,
        requires_engineer_review=True,
        config_used=cfg.to_dict(),
    )


# --------------------------------------------------------------------------
# Column matching inside a matched footing (supports rotated & nested blocks)
# --------------------------------------------------------------------------
def match_column_geometry(
    msp: Any,
    footing_rect: list[float] | tuple[float, float, float, float],
    footing_corners: list[list[float]] | None = None,
    config: MatchingConfig | None = None,
) -> ColumnMatchResult:
    """Find closed column outline(s) inside a footing footprint safely."""
    cfg = config or MatchingConfig()
    col_re = re.compile(cfg.column_layer_regex, re.I)
    fx0, fy0, fx1, fy1 = [float(v) for v in footing_rect]
    pad = 0.02 * max(fx1 - fx0, fy1 - fy0)
    f_pts = [(float(p[0]), float(p[1])) for p in footing_corners] if footing_corners else [
        (fx0, fy0), (fx1, fy0), (fx1, fy1), (fx0, fy1)
    ]
    area_footing = max(1.0, abs(_polygon_area(f_pts)))

    lines, polys, _rej = collect_primitives(msp, cfg)
    col_lines = [
        ln for ln in lines
        if col_re.search(ln["layer"] or "")
        and _point_in_polygon(ln["p1"][0], ln["p1"][1], f_pts, pad=pad)
        and _point_in_polygon(ln["p2"][0], ln["p2"][1], f_pts, pad=pad)
    ]

    raw: list[dict[str, Any]] = []
    for rec in polys:
        if not col_re.search(rec["layer"] or "") or not rec["closed"]:
            continue
        if not all(_point_in_polygon(p[0], p[1], f_pts, pad=pad) for p in rec["pts"]):
            continue
        norm = normalize_quad_geometry(rec["pts"], cfg.ortho_tolerance_deg, cfg.edge_ratio_tolerance)
        if norm:
            raw.append({
                "handle": rec["handle"],
                "geometry_type": rec["dxftype"],
                "layer": rec["layer"],
                "norm": norm,
            })

    tol = max(1e-3, 0.001 * max(fx1 - fx0, fy1 - fy0))
    if col_lines:
        for loop in _quads_from_lines(col_lines, tol):
            norm = normalize_quad_geometry(loop["pts"], cfg.ortho_tolerance_deg, cfg.edge_ratio_tolerance)
            if norm:
                raw.append({
                    "handle": loop["handle"],
                    "geometry_type": "LINE_LOOP",
                    "layer": col_lines[0]["layer"],
                    "norm": norm,
                })

    dedup: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in raw:
        norm = item["norm"]
        area = norm["area"]
        if 0.005 * area_footing <= area <= 0.45 * area_footing and norm["min_dim"] > 1.0:
            sig = _dedup_signature(norm, tol=max(0.5, norm["max_dim"] * 0.005))
            if sig not in dedup:
                dedup[sig] = item

    if not dedup:
        return ColumnMatchResult(status=MatchStatus.NO_MATCH.value, candidate_count=0)

    ranked = sorted(dedup.values(), key=lambda x: x["norm"]["area"], reverse=True)
    if len(ranked) > 1:
        # Flag if multiple distinct non-concentric columns appear inside the footing
        best_area = ranked[0]["norm"]["area"]
        second_area = ranked[1]["norm"]["area"]
        # Concentric hatch/outline doubles are tolerated; distinct separated outlines are ambiguous
        c1 = ranked[0]["norm"]["centroid"]
        c2 = ranked[1]["norm"]["centroid"]
        dist = math.hypot(c1[0] - c2[0], c1[1] - c2[1])
        if dist > 0.05 * ranked[0]["norm"]["max_dim"] and second_area >= 0.4 * best_area:
            return ColumnMatchResult(
                status=MatchStatus.AMBIGUOUS.value,
                candidate_count=len(ranked),
                candidates=[
                    {
                        "entity_handle": r["handle"],
                        "geometry_type": r["geometry_type"],
                        "layer": r["layer"],
                        "rect": [round(v, 2) for v in r["norm"]["aabb"]],
                        "area": round(r["norm"]["area"], 2),
                    }
                    for r in ranked[:5]
                ],
                warnings=["Multiple distinct column outlines found inside the footing footprint."],
                requires_user_selection=True,
            )

    best = ranked[0]
    norm = best["norm"]
    return ColumnMatchResult(
        status=MatchStatus.MATCHED.value,
        selected_entity_handle=best["handle"],
        geometry_type=best["geometry_type"],
        layer=best["layer"],
        rotation_degrees=norm["rotation_degrees"],
        corners=norm["corners"],
        rect=[round(v, 4) for v in norm["aabb"]],
        candidate_count=len(ranked),
    )
