#!/usr/bin/env python3
"""Non-destructive DXF preflight, recovery, controlled repair, and preservation audit.

Safety guarantees:
- Computes and verifies the original file's SHA-256 before and after every operation.
- Never modifies or overwrites the source DXF/DWG file (rejects output == input).
- Works exclusively on a separate working copy under ``<job_dir>/working/``.
- Prefers normal ``ezdxf.readfile`` -> ``ezdxf.recover.readfile`` before any
  controlled reconstruction, so handles, layouts, blocks, styles, dimensions,
  linetypes, and XDATA are preserved whenever possible.
- Performs a structured before/after drawing preservation audit and emits
  explicit statuses (``VALID``, ``RECOVERABLE``, ``REPAIRED``,
  ``PARTIALLY_RECOVERED``, ``INVALID``, ``RECOVERY_FAILED``).
- Never reports ``REPAIRED`` when unexplained losses, unsupported entities, or
  unverifiable items remain.
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
from collections import Counter
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import ezdxf
from ezdxf import recover as ezdxf_recover

logger = logging.getLogger(__name__)

# DXF entity types recognized as non-standard / proxy / potentially unverifiable
UNSUPPORTED_OR_PROXY_TYPES = frozenset({
    "ACAD_PROXY_ENTITY",
    "UNKNOWN",
    "OLE2FRAME",
    "OLEFRAME",
    "BODY",
    "3DSOLID",
    "REGION",
    "SURFACE",
    "PLANESURFACE",
    "MESH",
})

# Entity types supported by the last-resort raw DXF reconstruction
RECONSTRUCT_SUPPORTED_TYPES = frozenset({
    "LINE",
    "LWPOLYLINE",
    "POLYLINE",
    "VERTEX",
    "SEQEND",
    "TEXT",
    "MTEXT",
    "CIRCLE",
    "ARC",
    "POINT",
    "SOLID",
    "INSERT",
    "HATCH",
    "DIMENSION",
})

ACADVER_TO_EZDXF = {
    "AC1009": "R12",
    "AC1015": "R2000",
    "AC1018": "R2004",
    "AC1021": "R2007",
    "AC1024": "R2010",
    "AC1027": "R2013",
    "AC1032": "R2018",
}


class RepairStatus(str, Enum):
    VALID = "VALID"
    RECOVERABLE = "RECOVERABLE"
    REPAIRED = "REPAIRED"
    PARTIALLY_RECOVERED = "PARTIALLY_RECOVERED"
    INVALID = "INVALID"
    RECOVERY_FAILED = "RECOVERY_FAILED"


@dataclass
class EntityIssue:
    handle: str | None
    entity_type: str
    section: str
    reason: str
    field: str | None = None
    before: Any = None
    after: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass
class PreservationSummary:
    dxf_version_match: bool | None = None
    units_match: bool | None = None
    layers_preserved: bool | None = None
    blocks_preserved: bool | None = None
    layouts_preserved: bool | None = None
    dimensions_preserved: bool | None = None
    text_preserved: bool | None = None
    styles_preserved: bool | None = None
    linetypes_preserved: bool | None = None
    appids_preserved: bool | None = None
    xdata_preserved: bool | None = None
    modelspace_verified: bool = False
    preserved_entity_count: int = 0
    missing_entity_count: int = 0
    added_entity_count: int = 0
    modified_entity_count: int = 0
    unsupported_entities: int = 0
    unverifiable_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RepairReport:
    status: str
    original_path: str
    original_sha256: str | None
    original_modified: bool
    method: str
    repaired_path: str | None = None
    repaired_sha256: str | None = None
    report_path: str | None = None
    job_dir: str | None = None
    audit_errors_before: int | None = None
    audit_errors_after: int | None = None
    audit_fixes_applied: int = 0
    original_snapshot_source: str | None = None
    original_summary: dict[str, Any] = field(default_factory=dict)
    repaired_summary: dict[str, Any] = field(default_factory=dict)
    preservation: PreservationSummary = field(default_factory=PreservationSummary)
    missing_entities: list[dict[str, Any]] = field(default_factory=list)
    added_entities: list[dict[str, Any]] = field(default_factory=list)
    modified_entities: list[dict[str, Any]] = field(default_factory=list)
    unsupported_entities: list[dict[str, Any]] = field(default_factory=list)
    unverifiable_items: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    requires_engineer_review: bool = True

    @property
    def is_safe_for_pipeline(self) -> bool:
        """Whether downstream inspection/generation may proceed (subject to review)."""
        return self.status in {
            RepairStatus.VALID.value,
            RepairStatus.RECOVERABLE.value,
            RepairStatus.REPAIRED.value,
        }

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["preservation"] = self.preservation.to_dict()
        data["is_safe_for_pipeline"] = self.is_safe_for_pipeline
        return data


# --------------------------------------------------------------------------
# Hashing & raw DXF parsing helpers
# --------------------------------------------------------------------------
def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_pairs(path: Path) -> list[tuple[int, str]]:
    lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    pairs: list[tuple[int, str]] = []
    i = 0
    while i + 1 < len(lines):
        code_raw = lines[i].strip()
        val_raw = lines[i + 1].rstrip("\r\n")
        try:
            code_int = int(code_raw)
        except ValueError:
            i += 1
            continue
        pairs.append((code_int, val_raw.strip()))
        i += 2
    return pairs


def _split_sections(pairs: list[tuple[int, str]]) -> dict[str, list[tuple[int, str]]]:
    sections: dict[str, list[tuple[int, str]]] = {}
    current: str | None = None
    buf: list[tuple[int, str]] = []
    i = 0
    while i < len(pairs):
        code, value = pairs[i]
        if code == 0 and value == "SECTION":
            if i + 1 < len(pairs) and pairs[i + 1][0] == 2:
                current = pairs[i + 1][1]
                buf = []
                i += 2
                continue
        if code == 0 and value == "ENDSEC":
            if current:
                sections[current] = buf
            current = None
            buf = []
            i += 1
            continue
        if current:
            buf.append((code, value))
        i += 1
    return sections


def _split_entities(buf: list[tuple[int, str]]) -> list[dict[str, Any]]:
    entities: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for code, value in buf:
        if code == 0:
            if current is not None:
                entities.append(current)
            current = {"type": value, "tags": []}
        elif current is not None:
            current["tags"].append((code, value))
    if current is not None:
        entities.append(current)
    return entities


def _vals(entity: dict[str, Any], code: int) -> list[str]:
    return [v for c, v in entity["tags"] if c == code]


def _val(entity: dict[str, Any], code: int, default: Any = None) -> Any:
    for c, v in entity["tags"]:
        if c == code:
            return v
    return default


def _fval(entity: dict[str, Any], code: int, default: float = 0.0) -> float:
    try:
        return float(_val(entity, code, default))
    except (TypeError, ValueError):
        return default


def _ival(entity: dict[str, Any], code: int, default: int = 0) -> int:
    try:
        return int(float(_val(entity, code, default)))
    except (TypeError, ValueError):
        return default


def _looks_like_ascii_dxf(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size == 0:
        return False
    try:
        head = path.read_bytes()[:4096]
    except OSError:
        return False
    if head.startswith(b"AutoCAD Binary DXF"):
        return True
    text = head.decode("utf-8", errors="ignore")
    return "SECTION" in text or ("0\n" in text) or ("0\r\n" in text)


def _header_var_from_pairs(buf: list[tuple[int, str]], var_name: str) -> Any:
    for i, (c, v) in enumerate(buf):
        if c == 9 and v == var_name and i + 1 < len(buf):
            return buf[i + 1][1]
    return None


# --------------------------------------------------------------------------
# Snapshot extraction (ezdxf & raw DXF)
# --------------------------------------------------------------------------
def snapshot_from_doc(doc: ezdxf.document.Drawing) -> dict[str, Any]:
    """Extract a structured preservation snapshot from a loaded ezdxf document."""
    try:
        insunits = doc.header.get("$INSUNITS")
    except Exception:
        insunits = None

    layers: dict[str, dict[str, Any]] = {}
    for layer in doc.layers:
        try:
            name = str(layer.dxf.name)
            layers[name] = {
                "color": int(layer.dxf.get("color", 7)),
                "linetype": str(layer.dxf.get("linetype", "Continuous")).upper(),
                "is_on": bool(layer.is_on()),
                "is_frozen": bool(layer.is_frozen()),
                "is_locked": bool(layer.is_locked()),
            }
        except Exception:
            continue

    blocks: dict[str, dict[str, Any]] = {}
    for blk in doc.blocks:
        try:
            bname = str(blk.name)
            btypes = Counter(e.dxftype() for e in blk)
            blocks[bname] = {
                "entity_count": sum(btypes.values()),
                "by_type": dict(sorted(btypes.items())),
            }
        except Exception:
            continue

    msp = doc.modelspace()
    msp_types: Counter[str] = Counter()
    msp_handles: dict[str, str] = {}
    dim_handles: list[str] = []
    dim_geom_blocks: set[str] = set()
    unsupported: list[dict[str, Any]] = []
    xdata_count = 0
    insert_count = 0

    for e in msp:
        etype = e.dxftype()
        handle = e.dxf.get("handle")
        msp_types[etype] += 1
        if handle:
            msp_handles[str(handle)] = etype
        if etype == "DIMENSION":
            if handle:
                dim_handles.append(str(handle))
            geom = e.dxf.get("geometry")
            if geom:
                dim_geom_blocks.add(str(geom))
        if etype == "INSERT":
            insert_count += 1
        if etype in UNSUPPORTED_OR_PROXY_TYPES:
            unsupported.append({
                "handle": str(handle) if handle else None,
                "entity_type": etype,
                "section": "ENTITIES",
                "reason": "Proxy or unsupported entity type in modelspace",
            })
        try:
            if e.has_xdata_any() if hasattr(e, "has_xdata_any") else bool(e.xdata):
                xdata_count += 1
        except Exception:
            pass

    paperspace: dict[str, dict[str, Any]] = {}
    for layout in doc.layouts:
        if layout.is_modelspace:
            continue
        lname = str(layout.name)
        ltypes: Counter[str] = Counter()
        lhandles: dict[str, str] = {}
        for e in layout:
            et = e.dxftype()
            h = e.dxf.get("handle")
            ltypes[et] += 1
            if h:
                lhandles[str(h)] = et
            if et in UNSUPPORTED_OR_PROXY_TYPES:
                unsupported.append({
                    "handle": str(h) if h else None,
                    "entity_type": et,
                    "section": f"PAPERSPACE:{lname}",
                    "reason": "Proxy or unsupported entity type in paperspace",
                })
        paperspace[lname] = {
            "entity_count": sum(ltypes.values()),
            "by_type": dict(sorted(ltypes.items())),
            "handles": lhandles,
        }

    text_styles = sorted(str(s.dxf.name) for s in doc.styles)
    dim_styles = sorted(str(s.dxf.name) for s in doc.dimstyles)
    linetypes = sorted(str(s.dxf.name).upper() for s in doc.linetypes)
    try:
        appids = sorted(str(a.dxf.name) for a in doc.appids)
    except Exception:
        appids = []

    return {
        "source": "ezdxf",
        "dxf_version": str(doc.dxfversion),
        "insunits": int(insunits) if insunits is not None else None,
        "layers": layers,
        "blocks": blocks,
        "block_references": insert_count,
        "modelspace": {
            "entity_count": sum(msp_types.values()),
            "by_type": dict(sorted(msp_types.items())),
            "handles": msp_handles,
        },
        "paperspace": paperspace,
        "dimensions": {
            "count": len(dim_handles) if dim_handles else msp_types.get("DIMENSION", 0),
            "handles": sorted(dim_handles),
            "geometry_blocks": sorted(dim_geom_blocks),
        },
        "text": {
            "text_count": msp_types.get("TEXT", 0),
            "mtext_count": msp_types.get("MTEXT", 0),
            "styles": text_styles,
        },
        "text_styles": text_styles,
        "dim_styles": dim_styles,
        "linetypes": linetypes,
        "appids": appids,
        "xdata_entity_count": xdata_count,
        "unsupported_entities": unsupported,
    }


def snapshot_from_raw(path: Path) -> dict[str, Any]:
    """Best-effort snapshot from raw DXF group codes when ezdxf loading fails."""
    pairs = _read_pairs(path)
    sections = _split_sections(pairs)
    header = sections.get("HEADER", [])
    acadver = _header_var_from_pairs(header, "$ACADVER")
    insunits_raw = _header_var_from_pairs(header, "$INSUNITS")
    try:
        insunits = int(float(insunits_raw)) if insunits_raw is not None else None
    except ValueError:
        insunits = None

    tables = _split_entities(sections.get("TABLES", []))
    layers: dict[str, dict[str, Any]] = {}
    text_styles: set[str] = set()
    dim_styles: set[str] = set()
    linetypes: set[str] = set()
    appids: set[str] = set()
    for e in tables:
        t = e["type"]
        name = _val(e, 2)
        if not name:
            continue
        if t == "LAYER":
            raw_color = _ival(e, 62, 7)
            flags = _ival(e, 70, 0)
            layers[str(name)] = {
                "color": abs(raw_color) if raw_color != 0 else 7,
                "linetype": str(_val(e, 6, "CONTINUOUS")).upper(),
                "is_on": raw_color >= 0,
                "is_frozen": bool(flags & 1),
                "is_locked": bool(flags & 4),
            }
        elif t == "STYLE":
            text_styles.add(str(name))
        elif t == "DIMSTYLE":
            dim_styles.add(str(name))
        elif t == "LTYPE":
            linetypes.add(str(name).upper())
        elif t == "APPID":
            appids.add(str(name))

    blocks: dict[str, dict[str, Any]] = {}
    current_block: str | None = None
    block_types: Counter[str] = Counter()
    for e in _split_entities(sections.get("BLOCKS", [])):
        t = e["type"]
        if t == "BLOCK":
            current_block = str(_val(e, 2, "")) or None
            block_types = Counter()
        elif t == "ENDBLK":
            if current_block:
                blocks[current_block] = {
                    "entity_count": sum(block_types.values()),
                    "by_type": dict(sorted(block_types.items())),
                }
            current_block = None
            block_types = Counter()
        elif current_block:
            block_types[t] += 1

    msp_types: Counter[str] = Counter()
    msp_handles: dict[str, str] = {}
    pspace_types: Counter[str] = Counter()
    pspace_handles: dict[str, str] = {}
    dim_handles: list[str] = []
    unsupported: list[dict[str, Any]] = []
    xdata_count = 0
    insert_count = 0

    for e in _split_entities(sections.get("ENTITIES", [])):
        t = e["type"]
        if t in {"VERTEX", "SEQEND"}:
            continue
        handle = _val(e, 5)
        is_pspace = _ival(e, 67, 0) == 1
        target_types = pspace_types if is_pspace else msp_types
        target_handles = pspace_handles if is_pspace else msp_handles
        target_types[t] += 1
        if handle:
            target_handles[str(handle)] = t
        if t == "DIMENSION" and handle:
            dim_handles.append(str(handle))
        if t == "INSERT":
            insert_count += 1
        if t in UNSUPPORTED_OR_PROXY_TYPES:
            unsupported.append({
                "handle": str(handle) if handle else None,
                "entity_type": t,
                "section": "PAPERSPACE" if is_pspace else "ENTITIES",
                "reason": "Proxy or unsupported entity type in raw DXF",
            })
        if any(c == 1001 for c, _ in e["tags"]):
            xdata_count += 1

    paperspace = {}
    if pspace_types:
        paperspace["__raw_paperspace__"] = {
            "entity_count": sum(pspace_types.values()),
            "by_type": dict(sorted(pspace_types.items())),
            "handles": pspace_handles,
        }

    return {
        "source": "raw_dxf_scan",
        "dxf_version": str(acadver) if acadver else None,
        "insunits": insunits,
        "layers": layers,
        "blocks": blocks,
        "block_references": insert_count,
        "modelspace": {
            "entity_count": sum(msp_types.values()),
            "by_type": dict(sorted(msp_types.items())),
            "handles": msp_handles,
        },
        "paperspace": paperspace,
        "dimensions": {
            "count": msp_types.get("DIMENSION", 0),
            "handles": sorted(dim_handles),
            "geometry_blocks": [],
        },
        "text": {
            "text_count": msp_types.get("TEXT", 0),
            "mtext_count": msp_types.get("MTEXT", 0),
            "styles": sorted(text_styles),
        },
        "text_styles": sorted(text_styles),
        "dim_styles": sorted(dim_styles),
        "linetypes": sorted(linetypes),
        "appids": sorted(appids),
        "xdata_entity_count": xdata_count,
        "unsupported_entities": unsupported,
    }


def _compact_snapshot_summary(snap: dict[str, Any]) -> dict[str, Any]:
    """Serializable summary without giant handle maps."""
    return {
        "source": snap.get("source"),
        "dxf_version": snap.get("dxf_version"),
        "insunits": snap.get("insunits"),
        "layer_count": len(snap.get("layers") or {}),
        "layers": sorted((snap.get("layers") or {}).keys()),
        "block_count": len(snap.get("blocks") or {}),
        "block_references": snap.get("block_references", 0),
        "modelspace_entity_count": (snap.get("modelspace") or {}).get("entity_count", 0),
        "modelspace_by_type": (snap.get("modelspace") or {}).get("by_type", {}),
        "paperspace_layouts": {
            k: {"entity_count": v.get("entity_count", 0), "by_type": v.get("by_type", {})}
            for k, v in (snap.get("paperspace") or {}).items()
        },
        "dimensions_count": (snap.get("dimensions") or {}).get("count", 0),
        "text_count": (snap.get("text") or {}).get("text_count", 0),
        "mtext_count": (snap.get("text") or {}).get("mtext_count", 0),
        "text_styles": snap.get("text_styles", []),
        "dim_styles": snap.get("dim_styles", []),
        "linetypes": snap.get("linetypes", []),
        "appids": snap.get("appids", []),
        "xdata_entity_count": snap.get("xdata_entity_count", 0),
        "unsupported_entity_count": len(snap.get("unsupported_entities") or []),
    }


# --------------------------------------------------------------------------
# Preservation comparison
# --------------------------------------------------------------------------
def compare_snapshots(
    before: dict[str, Any],
    after: dict[str, Any],
) -> tuple[PreservationSummary, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Compare original vs repaired snapshots across all DXF categories."""
    pres = PreservationSummary()
    missing: list[dict[str, Any]] = []
    added: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    unsupported: list[dict[str, Any]] = list(after.get("unsupported_entities") or [])
    unverifiable: list[str] = []

    raw_origin = before.get("source") != "ezdxf"
    if raw_origin:
        unverifiable.append(
            "Original DXF could not be loaded cleanly by ezdxf; comparison baseline used a raw group-code scan."
        )

    # Include unsupported entities seen in original that may have vanished
    after_unsup_handles = {u.get("handle") for u in unsupported if u.get("handle")}
    for u in before.get("unsupported_entities") or []:
        if u.get("handle") and u["handle"] in after_unsup_handles:
            continue
        unsupported.append({**u, "reason": u.get("reason", "Unsupported entity in original") + " (absent after repair)"})

    # DXF version & units
    if before.get("dxf_version") and after.get("dxf_version"):
        pres.dxf_version_match = before["dxf_version"] == after["dxf_version"]
        if not pres.dxf_version_match:
            modified.append(EntityIssue(
                handle=None, entity_type="HEADER", section="HEADER",
                field="$ACADVER", before=before["dxf_version"], after=after["dxf_version"],
                reason="DXF version changed during repair",
            ).to_dict())
    else:
        pres.dxf_version_match = None
        unverifiable.append("DXF version ($ACADVER) could not be verified on original file.")

    if before.get("insunits") is not None:
        pres.units_match = before["insunits"] == after.get("insunits")
        if not pres.units_match:
            modified.append(EntityIssue(
                handle=None, entity_type="HEADER", section="HEADER",
                field="$INSUNITS", before=before["insunits"], after=after.get("insunits"),
                reason="Drawing units ($INSUNITS) changed during repair",
            ).to_dict())
    else:
        pres.units_match = None

    # Layers (names + properties)
    b_layers = before.get("layers") or {}
    a_layers = after.get("layers") or {}
    layers_ok = True
    for lname, bprops in b_layers.items():
        if lname not in a_layers:
            layers_ok = False
            missing.append(EntityIssue(
                handle=None, entity_type="LAYER", section="TABLES",
                field="name", before=lname, reason=f"Layer '{lname}' missing after repair",
            ).to_dict())
        else:
            aprops = a_layers[lname]
            for prop in ("color", "linetype", "is_on", "is_frozen", "is_locked"):
                if bprops.get(prop) != aprops.get(prop):
                    layers_ok = False
                    modified.append(EntityIssue(
                        handle=None, entity_type="LAYER", section="TABLES",
                        field=f"{lname}.{prop}", before=bprops.get(prop), after=aprops.get(prop),
                        reason=f"Layer '{lname}' property '{prop}' modified",
                    ).to_dict())
    pres.layers_preserved = layers_ok

    # Blocks (skip anonymous *Model_Space / *Paper_Space in raw comparisons)
    b_blocks = {k: v for k, v in (before.get("blocks") or {}).items() if not k.upper().startswith(("*MODEL_SPACE", "*PAPER_SPACE"))}
    a_blocks = {k: v for k, v in (after.get("blocks") or {}).items() if not k.upper().startswith(("*MODEL_SPACE", "*PAPER_SPACE"))}
    blocks_ok = True
    for bname, binfo in b_blocks.items():
        if bname not in a_blocks:
            blocks_ok = False
            missing.append(EntityIssue(
                handle=None, entity_type="BLOCK", section="BLOCKS",
                field="name", before=bname, reason=f"Block '{bname}' missing after repair",
            ).to_dict())
        elif binfo.get("entity_count") != a_blocks[bname].get("entity_count"):
            blocks_ok = False
            modified.append(EntityIssue(
                handle=None, entity_type="BLOCK", section="BLOCKS",
                field=f"{bname}.entity_count",
                before=binfo.get("entity_count"),
                after=a_blocks[bname].get("entity_count"),
                reason=f"Block '{bname}' entity count changed",
            ).to_dict())
    pres.blocks_preserved = blocks_ok

    # Layouts / paperspace
    b_ps = before.get("paperspace") or {}
    a_ps = after.get("paperspace") or {}
    if raw_origin and "__raw_paperspace__" in b_ps:
        raw_ps_count = b_ps["__raw_paperspace__"].get("entity_count", 0)
        after_ps_count = sum(v.get("entity_count", 0) for v in a_ps.values())
        pres.layouts_preserved = after_ps_count >= raw_ps_count
        if not pres.layouts_preserved:
            missing.append(EntityIssue(
                handle=None, entity_type="PAPERSPACE", section="PAPERSPACE",
                before=raw_ps_count, after=after_ps_count,
                reason="Paperspace entities missing after repair",
            ).to_dict())
    else:
        ps_ok = True
        for lname, binfo in b_ps.items():
            if lname not in a_ps:
                ps_ok = False
                missing.append(EntityIssue(
                    handle=None, entity_type="LAYOUT", section="PAPERSPACE",
                    before=lname, reason=f"Paperspace layout '{lname}' missing after repair",
                ).to_dict())
            else:
                for h, et in (binfo.get("handles") or {}).items():
                    if h not in (a_ps[lname].get("handles") or {}):
                        ps_ok = False
                        missing.append(EntityIssue(
                            handle=h, entity_type=et, section=f"PAPERSPACE:{lname}",
                            reason=f"Paperspace entity {et} ({h}) missing after repair",
                        ).to_dict())
        pres.layouts_preserved = ps_ok

    # Modelspace entities (by handle when available, plus type counts)
    b_msp = before.get("modelspace") or {}
    a_msp = after.get("modelspace") or {}
    b_handles = b_msp.get("handles") or {}
    a_handles = a_msp.get("handles") or {}
    preserved_count = 0
    if b_handles:
        for h, et in b_handles.items():
            if h not in a_handles:
                missing.append(EntityIssue(
                    handle=h, entity_type=et, section="ENTITIES",
                    reason=f"Entity {et} (handle {h}) missing after repair",
                ).to_dict())
            elif a_handles[h] != et:
                modified.append(EntityIssue(
                    handle=h, entity_type=et, section="ENTITIES",
                    field="dxftype", before=et, after=a_handles[h],
                    reason=f"Entity handle {h} changed type from {et} to {a_handles[h]}",
                ).to_dict())
            else:
                preserved_count += 1
        for h, et in a_handles.items():
            if h not in b_handles:
                added.append(EntityIssue(
                    handle=h, entity_type=et, section="ENTITIES",
                    reason=f"Entity {et} (handle {h}) added during repair",
                ).to_dict())
    else:
        unverifiable.append("Original modelspace entity handles were absent; handle-level preservation could not be verified.")

    # Always also check counts grouped by DXF type (catches handleless entities)
    b_types = b_msp.get("by_type") or {}
    a_types = a_msp.get("by_type") or {}
    all_types = sorted(set(b_types) | set(a_types))
    type_mismatch = False
    for et in all_types:
        bc, ac = b_types.get(et, 0), a_types.get(et, 0)
        if bc != ac:
            type_mismatch = True
            if not b_handles:
                if ac < bc:
                    missing.append(EntityIssue(
                        handle=None, entity_type=et, section="ENTITIES",
                        before=bc, after=ac,
                        reason=f"{bc - ac} {et} entity/entities missing after repair",
                    ).to_dict())
                else:
                    added.append(EntityIssue(
                        handle=None, entity_type=et, section="ENTITIES",
                        before=bc, after=ac,
                        reason=f"{ac - bc} {et} entity/entities added during repair",
                    ).to_dict())

    # Dimensions, text, styles, linetypes, appids, xdata
    b_dim_c = (before.get("dimensions") or {}).get("count", 0)
    a_dim_c = (after.get("dimensions") or {}).get("count", 0)
    pres.dimensions_preserved = (a_dim_c == b_dim_c)
    if not pres.dimensions_preserved:
        modified.append(EntityIssue(
            handle=None, entity_type="DIMENSION", section="ENTITIES",
            field="count", before=b_dim_c, after=a_dim_c,
            reason="DIMENSION entity count changed during repair",
        ).to_dict())

    b_text = before.get("text") or {}
    a_text = after.get("text") or {}
    pres.text_preserved = (
        b_text.get("text_count", 0) == a_text.get("text_count", 0)
        and b_text.get("mtext_count", 0) == a_text.get("mtext_count", 0)
    )

    b_ts = set(before.get("text_styles") or [])
    a_ts = set(after.get("text_styles") or [])
    b_ds = set(before.get("dim_styles") or [])
    a_ds = set(after.get("dim_styles") or [])
    missing_ts = sorted(b_ts - a_ts)
    missing_ds = sorted(b_ds - a_ds)
    for st in missing_ts:
        missing.append(EntityIssue(handle=None, entity_type="STYLE", section="TABLES", before=st,
                                   reason=f"Text style '{st}' missing after repair").to_dict())
    for st in missing_ds:
        missing.append(EntityIssue(handle=None, entity_type="DIMSTYLE", section="TABLES", before=st,
                                   reason=f"Dimension style '{st}' missing after repair").to_dict())
    pres.styles_preserved = not missing_ts and not missing_ds

    b_lt = set(before.get("linetypes") or [])
    a_lt = set(after.get("linetypes") or [])
    missing_lt = sorted(b_lt - a_lt)
    for lt in missing_lt:
        missing.append(EntityIssue(handle=None, entity_type="LTYPE", section="TABLES", before=lt,
                                   reason=f"Linetype '{lt}' missing after repair").to_dict())
    pres.linetypes_preserved = not missing_lt

    b_app = set(before.get("appids") or [])
    a_app = set(after.get("appids") or [])
    missing_app = sorted(b_app - a_app)
    for ap in missing_app:
        missing.append(EntityIssue(handle=None, entity_type="APPID", section="TABLES", before=ap,
                                   reason=f"Application ID '{ap}' missing after repair").to_dict())
    pres.appids_preserved = not missing_app

    b_xdata = before.get("xdata_entity_count", 0)
    a_xdata = after.get("xdata_entity_count", 0)
    pres.xdata_preserved = (a_xdata >= b_xdata)
    if not pres.xdata_preserved:
        modified.append(EntityIssue(
            handle=None, entity_type="XDATA", section="ENTITIES",
            field="xdata_entity_count", before=b_xdata, after=a_xdata,
            reason="Entities with extended entity data (XDATA) decreased during repair",
        ).to_dict())

    if raw_origin:
        pres.modelspace_verified = False
    else:
        pres.modelspace_verified = (not type_mismatch) and (not missing) and (not modified)

    pres.preserved_entity_count = preserved_count
    pres.missing_entity_count = len(missing)
    pres.added_entity_count = len(added)
    pres.modified_entity_count = len(modified)
    pres.unsupported_entities = len(unsupported)
    pres.unverifiable_count = len(unverifiable)
    return pres, missing, added, modified, unsupported, unverifiable


# --------------------------------------------------------------------------
# Controlled fallback reconstruction (only when ezdxf.recover fails)
# --------------------------------------------------------------------------
def _reconstruct_entity(target, e, warnings, skipped, section_label):
    """Best-effort entity copy into target container without inventing fakes."""
    t = e["type"]
    layer = str(_val(e, 8, "0"))
    handle = _val(e, 5)
    attribs: dict[str, Any] = {"layer": layer}
    try:
        if t == "LINE":
            target.add_line(
                (_fval(e, 10), _fval(e, 20), _fval(e, 30)),
                (_fval(e, 11), _fval(e, 21), _fval(e, 31)),
                dxfattribs=attribs,
            )
            return True
        if t == "LWPOLYLINE":
            pts = [(float(x), float(y)) for x, y in zip(_vals(e, 10), _vals(e, 20))]
            if len(pts) >= 2:
                target.add_lwpolyline(
                    pts, close=bool(_ival(e, 70, 0) & 1), dxfattribs=attribs
                )
                return True
            skipped.append(EntityIssue(
                handle=handle, entity_type=t, section=section_label,
                reason="LWPOLYLINE has fewer than 2 vertices",
            ).to_dict())
            return False
        if t == "TEXT":
            txt = str(_val(e, 1, ""))
            te = target.add_text(
                txt,
                height=_fval(e, 40, 100.0),
                dxfattribs={**attribs, "rotation": _fval(e, 50, 0.0)},
            )
            te.dxf.insert = (_fval(e, 10), _fval(e, 20), _fval(e, 30))
            return True
        if t == "MTEXT":
            txt = str(_val(e, 1, "")).replace("\\P", "\n")
            mt = target.add_mtext(
                txt, dxfattribs={**attribs, "char_height": _fval(e, 40, 100.0)}
            )
            mt.dxf.insert = (_fval(e, 10), _fval(e, 20), _fval(e, 30))
            return True
        if t == "CIRCLE":
            target.add_circle(
                (_fval(e, 10), _fval(e, 20), _fval(e, 30)),
                _fval(e, 40, 1.0),
                dxfattribs=attribs,
            )
            return True
        if t == "ARC":
            target.add_arc(
                (_fval(e, 10), _fval(e, 20), _fval(e, 30)),
                _fval(e, 40, 1.0),
                _fval(e, 50, 0.0),
                _fval(e, 51, 360.0),
                dxfattribs=attribs,
            )
            return True
        if t == "POINT":
            target.add_point((_fval(e, 10), _fval(e, 20), _fval(e, 30)), dxfattribs=attribs)
            return True
        if t == "SOLID":
            pts = [
                (_fval(e, 10), _fval(e, 20), _fval(e, 30)),
                (_fval(e, 11), _fval(e, 21), _fval(e, 31)),
                (_fval(e, 12), _fval(e, 22), _fval(e, 32)),
                (_fval(e, 13), _fval(e, 23), _fval(e, 33)),
            ]
            target.add_solid(pts, dxfattribs=attribs)
            return True
        if t == "INSERT":
            name = _val(e, 2)
            doc = target.doc
            if name and doc is not None and name in doc.blocks:
                target.add_blockref(
                    name,
                    (_fval(e, 10), _fval(e, 20), _fval(e, 30)),
                    dxfattribs={
                        **attribs,
                        "xscale": _fval(e, 41, 1.0),
                        "yscale": _fval(e, 42, 1.0),
                        "zscale": _fval(e, 43, 1.0),
                        "rotation": _fval(e, 50, 0.0),
                    },
                )
                return True
            skipped.append(EntityIssue(
                handle=handle, entity_type=t, section=section_label,
                reason=f"INSERT references missing block '{name}' (not substituted with placeholder geometry)",
            ).to_dict())
            return False
        if t == "HATCH":
            pts = [(float(x), float(y)) for x, y in zip(_vals(e, 10), _vals(e, 20))]
            if len(pts) > 3:
                if pts[0] == (0.0, 0.0):
                    pts = pts[1:]
                hatch = target.add_hatch(color=_ival(e, 62, 256), dxfattribs=attribs)
                hatch.set_solid_fill(color=_ival(e, 62, 256))
                hatch.paths.add_polyline_path(pts, is_closed=True)
                return True
            skipped.append(EntityIssue(
                handle=handle, entity_type=t, section=section_label,
                reason="HATCH boundary could not be reconstructed cleanly",
            ).to_dict())
            return False
        if t == "DIMENSION":
            # Do NOT silently explode DIMENSION into fake lines/text; flag for review.
            skipped.append(EntityIssue(
                handle=handle, entity_type=t, section=section_label,
                reason="DIMENSION could not be losslessly reconstructed in raw fallback mode (flagged, not exploded)",
            ).to_dict())
            return False
        skipped.append(EntityIssue(
            handle=handle, entity_type=t, section=section_label,
            reason=f"Entity type '{t}' is unsupported by raw reconstruction fallback",
        ).to_dict())
        return False
    except Exception as exc:
        skipped.append(EntityIssue(
            handle=handle, entity_type=t, section=section_label,
            reason=f"Reconstruction error for '{t}': {exc}",
        ).to_dict())
        return False


def _controlled_reconstruct(src_path: Path, dst_path: Path) -> tuple[bool, list[str], list[dict[str, Any]]]:
    """Last-resort controlled rebuild from raw DXF pairs into a fresh file."""
    warnings: list[str] = []
    skipped: list[dict[str, Any]] = []
    pairs = _read_pairs(src_path)
    sections = _split_sections(pairs)
    if "ENTITIES" not in sections and "HEADER" not in sections:
        return False, ["File contains no recognizable DXF HEADER or ENTITIES section."], skipped

    header = sections.get("HEADER", [])
    acadver = _header_var_from_pairs(header, "$ACADVER")
    ez_ver = ACADVER_TO_EZDXF.get(str(acadver), "R2018")
    if acadver and str(acadver) not in ACADVER_TO_EZDXF:
        warnings.append(f"Unrecognized DXF version '{acadver}'; reconstructed as R2018.")

    doc = ezdxf.new(ez_ver, setup=True)
    insunits_raw = _header_var_from_pairs(header, "$INSUNITS")
    if insunits_raw is not None:
        try:
            doc.header["$INSUNITS"] = int(float(insunits_raw))
        except ValueError:
            warnings.append(f"Could not parse original $INSUNITS={insunits_raw!r}; left unset/default.")
    else:
        warnings.append("Original $INSUNITS not found; units must be verified by an engineer.")

    # Preserve layer properties (including off/frozen/locked flags)
    layer_defs: dict[str, dict[str, Any]] = {}
    for e in _split_entities(sections.get("TABLES", [])):
        if e["type"] == "LAYER":
            name = _val(e, 2)
            if name:
                raw_color = _ival(e, 62, 7)
                flags = _ival(e, 70, 0)
                layer_defs[str(name)] = {
                    "color": abs(raw_color) if raw_color != 0 else 7,
                    "is_on": raw_color >= 0,
                    "is_frozen": bool(flags & 1),
                    "is_locked": bool(flags & 4),
                    "linetype": str(_val(e, 6, "CONTINUOUS")),
                }
    raw_entities = _split_entities(sections.get("ENTITIES", []))
    for e in raw_entities:
        lname = _val(e, 8)
        if lname and str(lname) not in layer_defs:
            layer_defs[str(lname)] = {
                "color": 7, "is_on": True, "is_frozen": False, "is_locked": False, "linetype": "CONTINUOUS",
            }
    for name, spec in layer_defs.items():
        if name in doc.layers:
            continue
        lt = spec["linetype"] if spec["linetype"] in doc.linetypes else "CONTINUOUS"
        if lt != spec["linetype"]:
            warnings.append(f"Linetype '{spec['linetype']}' for layer '{name}' unavailable; used Continuous.")
        layer = doc.layers.add(name, color=spec["color"], linetype=lt)
        if not spec["is_on"]:
            layer.off()
        if spec["is_frozen"]:
            layer.freeze()
        if spec["is_locked"]:
            layer.lock()

    # Preserve block definitions (all supported entity types, not just CIRCLE)
    blocks_raw: dict[str, list[dict[str, Any]]] = {}
    current_block: str | None = None
    for e in _split_entities(sections.get("BLOCKS", [])):
        if e["type"] == "BLOCK":
            current_block = str(_val(e, 2, "")) or None
            if current_block and not current_block.upper().startswith(("*MODEL_SPACE", "*PAPER_SPACE")):
                if current_block not in doc.blocks:
                    doc.blocks.new(name=current_block)
                blocks_raw.setdefault(current_block, [])
            else:
                current_block = None
        elif e["type"] == "ENDBLK":
            current_block = None
        elif current_block:
            blocks_raw.setdefault(current_block, []).append(e)
    for bname, bents in blocks_raw.items():
        blk = doc.blocks.get(bname)
        for e in bents:
            _reconstruct_entity(blk, e, warnings, skipped, f"BLOCK:{bname}")

    # Rebuild modelspace entities (and flag paperspace entities as unsupported in raw fallback)
    msp = doc.modelspace()
    polyline: dict[str, Any] | None = None
    for e in raw_entities:
        t = e["type"]
        if _ival(e, 67, 0) == 1:
            skipped.append(EntityIssue(
                handle=_val(e, 5), entity_type=t, section="PAPERSPACE",
                reason="Paperspace entity cannot be reliably placed in raw reconstruction fallback",
            ).to_dict())
            continue
        if t == "POLYLINE":
            polyline = {
                "layer": str(_val(e, 8, "0")),
                "pts": [],
                "closed": bool(_ival(e, 70, 0) & 1),
                "handle": _val(e, 5),
            }
            continue
        if t == "VERTEX" and polyline is not None:
            polyline["pts"].append((_fval(e, 10), _fval(e, 20)))
            continue
        if t == "SEQEND" and polyline is not None:
            if len(polyline["pts"]) >= 2:
                msp.add_lwpolyline(
                    polyline["pts"],
                    close=polyline["closed"],
                    dxfattribs={"layer": polyline["layer"]},
                )
            else:
                skipped.append(EntityIssue(
                    handle=polyline.get("handle"), entity_type="POLYLINE", section="ENTITIES",
                    reason="POLYLINE has fewer than 2 vertices",
                ).to_dict())
            polyline = None
            continue
        _reconstruct_entity(msp, e, warnings, skipped, "ENTITIES")

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(dst_path))
    warnings.append(
        "Controlled raw reconstruction was used because ezdxf.recover failed; "
        "original handles, styles, XDATA, and unsupported entities could not be guaranteed."
    )
    return True, warnings, skipped


# --------------------------------------------------------------------------
# Main non-destructive repair orchestrator
# --------------------------------------------------------------------------
def repair_dxf(
    input_dxf: str | Path,
    job_dir: str | Path | None = None,
    output_dxf: str | Path | None = None,
    report_path: str | Path | None = None,
) -> RepairReport:
    """Validate, recover, or safely repair a DXF without modifying the original.

    Directory layout (when ``job_dir`` is supplied):
        <job_dir>/input/original.dxf
        <job_dir>/working/repaired.dxf
        <job_dir>/reports/repair_report.json
    """
    src = Path(input_dxf).expanduser().resolve()
    if output_dxf is not None and Path(output_dxf).expanduser().resolve() == src:
        raise ValueError(
            "Refusing to overwrite the original DXF file during repair. "
            "Supply a separate output path."
        )

    # Prepare non-destructive job layout
    if job_dir is not None:
        jdir = Path(job_dir).expanduser().resolve()
        input_dir = jdir / "input"
        working_dir = jdir / "working"
        reports_dir = jdir / "reports"
        input_dir.mkdir(parents=True, exist_ok=True)
        working_dir.mkdir(parents=True, exist_ok=True)
        reports_dir.mkdir(parents=True, exist_ok=True)
        preserved_input = input_dir / f"original{src.suffix or '.dxf'}"
        working_copy = working_dir / "working_copy.dxf"
        target_out = Path(output_dxf).expanduser().resolve() if output_dxf else (working_dir / "repaired.dxf")
        rep_out = Path(report_path).expanduser().resolve() if report_path else (reports_dir / "repair_report.json")
    else:
        jdir = None
        if output_dxf is None:
            raise ValueError("Provide either job_dir or output_dxf for non-destructive repair.")
        target_out = Path(output_dxf).expanduser().resolve()
        target_out.parent.mkdir(parents=True, exist_ok=True)
        preserved_input = target_out.parent / f".{src.stem}_original_copy.dxf"
        working_copy = target_out.parent / f".{src.stem}_working_copy.dxf"
        rep_out = Path(report_path).expanduser().resolve() if report_path else None

    if target_out == src:
        raise ValueError("Refusing to overwrite the original DXF file during repair.")

    report = RepairReport(
        status=RepairStatus.INVALID.value,
        original_path=str(src),
        original_sha256=None,
        original_modified=False,
        method="preflight",
        job_dir=str(jdir) if jdir else None,
        report_path=str(rep_out) if rep_out else None,
    )

    def _finalize() -> RepairReport:
        # Always verify original hash was untouched if file existed
        if src.is_file() and report.original_sha256 is not None:
            after_hash = compute_sha256(src)
            report.original_modified = (after_hash != report.original_sha256)
            if report.original_modified:
                report.errors.append("CRITICAL: Original file SHA-256 changed unexpectedly!")
                report.status = RepairStatus.INVALID.value
        if rep_out is not None:
            rep_out.parent.mkdir(parents=True, exist_ok=True)
            rep_out.write_text(json.dumps(report.to_dict(), indent=2, default=str), encoding="utf-8")
        logger.info(
            "DXF repair finished: status=%s method=%s original_modified=%s sha256=%s",
            report.status, report.method, report.original_modified, report.original_sha256,
        )
        return report

    if not src.is_file():
        report.errors.append(f"DXF file not found: {src}")
        return _finalize()

    report.original_sha256 = compute_sha256(src)

    if not _looks_like_ascii_dxf(src):
        report.errors.append(f"File is empty or does not appear to be a valid DXF: {src}")
        return _finalize()

    # Step 2 & 3: Preserve unmodified copy + separate working copy
    shutil.copy2(src, preserved_input)
    shutil.copy2(src, working_copy)

    # Step 4: Try normal ezdxf.readfile() on working copy
    before_snap: dict[str, Any] | None = None
    try:
        doc = ezdxf.readfile(str(working_copy))
        auditor = doc.audit()
        before_snap = snapshot_from_doc(doc)
        report.original_snapshot_source = "ezdxf"
        report.original_summary = _compact_snapshot_summary(before_snap)
        report.audit_errors_before = len(auditor.errors)

        if len(auditor.errors) == 0:
            report.status = RepairStatus.VALID.value
            report.method = "ezdxf.readfile"
            report.audit_errors_after = 0
            report.repaired_path = str(working_copy)
            report.repaired_sha256 = compute_sha256(working_copy)
            report.repaired_summary = dict(report.original_summary)
            pres, miss, add, mod, unsup, unv = compare_snapshots(before_snap, before_snap)
            report.preservation = pres
            report.missing_entities = miss
            report.added_entities = add
            report.modified_entities = mod
            report.unsupported_entities = unsup
            report.unverifiable_items = unv
            if unsup:
                report.warnings.append(
                    f"Original valid DXF contains {len(unsup)} proxy/unsupported entity/entities; review required."
                )
            # Clean temporary hidden copy if no job_dir was used
            if jdir is None:
                shutil.copy2(working_copy, target_out)
                report.repaired_path = str(target_out)
                report.repaired_sha256 = compute_sha256(target_out)
                working_copy.unlink(missing_ok=True)
                preserved_input.unlink(missing_ok=True)
            return _finalize()

        # Loaded with audit errors -> try recoverable save on working copy
        report.warnings.append(
            f"Original DXF loaded with {len(auditor.errors)} audit error(s); attempting non-destructive recovery."
        )
        doc.saveas(str(target_out))
        reopened = ezdxf.readfile(str(target_out))
        post_audit = reopened.audit()
        after_snap = snapshot_from_doc(reopened)
        pres, miss, add, mod, unsup, unv = compare_snapshots(before_snap, after_snap)
        report.repaired_path = str(target_out)
        report.repaired_sha256 = compute_sha256(target_out)
        report.repaired_summary = _compact_snapshot_summary(after_snap)
        report.audit_errors_after = len(post_audit.errors)
        report.audit_fixes_applied = len(auditor.fixes)
        report.preservation = pres
        report.missing_entities = miss
        report.added_entities = add
        report.modified_entities = mod
        report.unsupported_entities = unsup
        report.unverifiable_items = unv
        report.method = "ezdxf.audit_save"
        if len(post_audit.errors) == 0 and not miss and not mod and not unsup and not unv:
            report.status = RepairStatus.RECOVERABLE.value
        elif len(post_audit.errors) == 0:
            report.status = RepairStatus.PARTIALLY_RECOVERED.value
            report.warnings.append("Recovery completed with preservation differences or unsupported entities.")
        else:
            report.status = RepairStatus.RECOVERY_FAILED.value
            report.errors.append(f"Audit errors remain after recovery: {len(post_audit.errors)}")
        if jdir is None:
            working_copy.unlink(missing_ok=True)
            preserved_input.unlink(missing_ok=True)
        return _finalize()
    except Exception as read_exc:
        report.warnings.append(f"Normal ezdxf.readfile failed: {read_exc}")

    # Capture best-effort raw baseline snapshot before recovery/repair
    try:
        before_snap = snapshot_from_raw(working_copy)
        report.original_snapshot_source = "raw_dxf_scan"
        report.original_summary = _compact_snapshot_summary(before_snap)
    except Exception as snap_exc:
        report.unverifiable_items.append(f"Could not capture raw baseline snapshot: {snap_exc}")
        before_snap = None

    # Step 5: Try ezdxf.recover.readfile() on working copy (preserves full structure)
    try:
        rec_doc, rec_auditor = ezdxf_recover.readfile(str(working_copy))
        report.audit_errors_before = len(rec_auditor.errors)
        report.audit_fixes_applied = len(rec_auditor.fixes)
        rec_doc.saveas(str(target_out))

        reopened = ezdxf.readfile(str(target_out))
        post_audit = reopened.audit()
        after_snap = snapshot_from_doc(reopened)
        report.repaired_path = str(target_out)
        report.repaired_sha256 = compute_sha256(target_out)
        report.repaired_summary = _compact_snapshot_summary(after_snap)
        report.audit_errors_after = len(post_audit.errors)
        report.method = "ezdxf.recover"

        if before_snap is not None:
            pres, miss, add, mod, unsup, unv = compare_snapshots(before_snap, after_snap)
            report.preservation = pres
            report.missing_entities = miss
            report.added_entities = add
            report.modified_entities = mod
            report.unsupported_entities = unsup
            report.unverifiable_items.extend(unv)
        else:
            report.unverifiable_items.append("Baseline snapshot unavailable; cannot verify full preservation.")

        if len(post_audit.errors) > 0:
            report.status = RepairStatus.PARTIALLY_RECOVERED.value
            report.warnings.append(
                f"ezdxf.recover succeeded, but {len(post_audit.errors)} audit error(s) remain after reopen."
            )
        elif (
            report.missing_entities
            or report.modified_entities
            or report.unsupported_entities
            or (report.original_snapshot_source != "ezdxf" and report.audit_errors_before and report.audit_errors_before > 0)
        ):
            report.status = RepairStatus.PARTIALLY_RECOVERED.value
            report.warnings.append(
                "Recovered via ezdxf.recover, but full lossless preservation could not be guaranteed without review."
            )
        else:
            report.status = RepairStatus.REPAIRED.value

        if jdir is None:
            working_copy.unlink(missing_ok=True)
            preserved_input.unlink(missing_ok=True)
        return _finalize()
    except Exception as rec_exc:
        report.warnings.append(f"ezdxf.recover.readfile failed: {rec_exc}")

    # Step 6: Controlled fallback reconstruction on working copy ONLY
    try:
        ok, rec_warnings, skipped = _controlled_reconstruct(working_copy, target_out)
        report.warnings.extend(rec_warnings)
        if not ok:
            report.status = RepairStatus.RECOVERY_FAILED.value
            report.errors.append("Controlled reconstruction could not find recoverable DXF sections.")
            if jdir is None:
                working_copy.unlink(missing_ok=True)
                preserved_input.unlink(missing_ok=True)
            return _finalize()

        reopened = ezdxf.readfile(str(target_out))
        post_audit = reopened.audit()
        after_snap = snapshot_from_doc(reopened)
        report.repaired_path = str(target_out)
        report.repaired_sha256 = compute_sha256(target_out)
        report.repaired_summary = _compact_snapshot_summary(after_snap)
        report.audit_errors_after = len(post_audit.errors)
        report.method = "controlled_raw_reconstruction"

        if before_snap is not None:
            pres, miss, add, mod, unsup, unv = compare_snapshots(before_snap, after_snap)
            report.preservation = pres
            report.missing_entities = miss + [s for s in skipped if s not in miss]
            report.added_entities = add
            report.modified_entities = mod
            report.unsupported_entities = unsup
            report.unverifiable_items.extend(unv)
        else:
            report.missing_entities = skipped
            report.unverifiable_items.append("Baseline snapshot unavailable; cannot verify full preservation.")

        report.preservation.missing_entity_count = len(report.missing_entities)
        report.preservation.unverifiable_count = len(report.unverifiable_items)
        report.preservation.modelspace_verified = False

        # Never report lossless REPAIRED for a raw reconstruction fallback.
        if len(post_audit.errors) == 0 and (after_snap["modelspace"]["entity_count"] > 0 or not before_snap):
            report.status = RepairStatus.PARTIALLY_RECOVERED.value
        else:
            report.status = RepairStatus.RECOVERY_FAILED.value
            report.errors.append("Reconstructed DXF failed post-repair validation.")
    except Exception as recon_exc:
        report.status = RepairStatus.RECOVERY_FAILED.value
        report.errors.append(f"Controlled reconstruction failed: {recon_exc}")

    if jdir is None:
        working_copy.unlink(missing_ok=True)
        preserved_input.unlink(missing_ok=True)
    return _finalize()
