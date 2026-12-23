#!/usr/bin/env python3
"""Repair minimal/hand-written DXF files that lack required subclass markers.

The tool re-reads raw group-code pairs and rebuilds a clean AC1018 DXF with the
supported entities (LINE, LWPOLYLINE, POLYLINE, TEXT, MTEXT, CIRCLE, ARC,
INSERT, HATCH and simple DIMENSION callouts). Input files are never modified.

Usage:
    python3 repair_structural_dxf.py <input.dxf> --output <repaired.dxf> [--report report.json]
"""
import argparse
import json
from collections import Counter
from pathlib import Path

import ezdxf


def read_pairs(path):
    lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    pairs = []
    i = 0
    while i + 1 < len(lines):
        code = lines[i].strip()
        value = lines[i + 1].rstrip("\r\n")
        try:
            code_int = int(code)
        except ValueError:
            i += 1
            continue
        pairs.append((code_int, value.strip()))
        i += 2
    return pairs


def split_sections(pairs):
    sections = {}
    current = None
    buf = []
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


def split_entities(buf):
    entities = []
    current = None
    for code, value in buf:
        if code == 0:
            if current:
                entities.append(current)
            current = {"type": value, "tags": []}
        elif current is not None:
            current["tags"].append((code, value))
    if current:
        entities.append(current)
    return entities


def vals(entity, code):
    code = int(code)
    return [v for c, v in entity["tags"] if c == code]


def val(entity, code, default=None):
    code = int(code)
    for c, v in entity["tags"]:
        if c == code:
            return v
    return default


def fval(entity, code, default=0.0):
    try:
        return float(val(entity, code, default))
    except (TypeError, ValueError):
        return default


def repair(input_dxf, output_dxf, report_path=None):
    input_dxf = Path(input_dxf).resolve()
    output_dxf = Path(output_dxf).resolve()
    output_dxf.parent.mkdir(parents=True, exist_ok=True)
    pairs = read_pairs(input_dxf)
    sections = split_sections(pairs)
    entities = split_entities(sections.get("ENTITIES", []))

    doc = ezdxf.new("R2018", setup=True)
    doc.units = 4  # millimetres
    msp = doc.modelspace()

    # Layers
    layer_defs = {}
    for e in split_entities(sections.get("TABLES", [])):
        if e["type"] == "LAYER":
            name = val(e, "2")
            if name:
                layer_defs[name] = {"color": int(fval(e, "62", 7)) or 7, "linetype": val(e, "6", "CONTINUOUS")}
    for e in entities:
        name = val(e, "8")
        if name:
            layer_defs.setdefault(name, {"color": 7, "linetype": "CONTINUOUS"})
    for name, spec in layer_defs.items():
        if name in doc.layers:
            continue
        color = spec["color"]
        if color < 0:
            color = 7
        lt = spec["linetype"] if spec["linetype"] in doc.linetypes else "CONTINUOUS"
        doc.layers.add(name, color=color, linetype=lt)

    # Blocks
    blocks = {}
    block_entities = split_entities(sections.get("BLOCKS", []))
    current_block = None
    for e in block_entities:
        if e["type"] == "BLOCK":
            current_block = val(e, "2")
            if current_block and current_block not in doc.blocks:
                doc.blocks.new(name=current_block)
                blocks[current_block] = []
        elif e["type"] == "ENDBLK":
            current_block = None
        elif current_block:
            blocks.setdefault(current_block, []).append(e)
    for name, ents in blocks.items():
        block = doc.blocks.get(name)
        for e in ents:
            if e["type"] == "CIRCLE":
                block.add_circle((fval(e, "10"), fval(e, "20")), fval(e, "40", 1.0),
                                 dxfattribs={"layer": val(e, "8", "0")})

    counts = Counter()
    polyline = None
    for e in entities:
        t = e["type"]
        layer = val(e, "8", "0")
        attribs = {"layer": layer}
        try:
            if t == "LINE":
                msp.add_line((fval(e, "10"), fval(e, "20")), (fval(e, "11"), fval(e, "21")), dxfattribs=attribs)
                counts[t] += 1
            elif t == "LWPOLYLINE":
                pts = list(zip([float(x) for x in vals(e, "10")], [float(y) for y in vals(e, "20")]))
                if len(pts) >= 2:
                    msp.add_lwpolyline(pts, close=bool(int(fval(e, "70", 0)) & 1), dxfattribs=attribs)
                    counts[t] += 1
            elif t == "POLYLINE":
                polyline = {"layer": layer, "pts": [], "closed": bool(int(fval(e, "70", 0)) & 1)}
            elif t == "VERTEX" and polyline is not None:
                polyline["pts"].append((fval(e, "10"), fval(e, "20")))
            elif t == "SEQEND" and polyline is not None:
                if len(polyline["pts"]) >= 2:
                    msp.add_lwpolyline(polyline["pts"], close=polyline["closed"], dxfattribs={"layer": polyline["layer"]})
                    counts["POLYLINE"] += 1
                polyline = None
            elif t == "TEXT":
                txt = val(e, "1", "")
                text = msp.add_text(txt, height=fval(e, "40", 100.0), dxfattribs={**attribs, "rotation": fval(e, "50", 0.0)})
                text.dxf.insert = (fval(e, "10"), fval(e, "20"))
                counts[t] += 1
            elif t == "MTEXT":
                txt = val(e, "1", "").replace("\\P", "\n")
                mt = msp.add_mtext(txt, dxfattribs={**attribs, "char_height": fval(e, "40", 100.0)})
                mt.dxf.insert = (fval(e, "10"), fval(e, "20"))
                counts[t] += 1
            elif t == "CIRCLE":
                msp.add_circle((fval(e, "10"), fval(e, "20")), fval(e, "40", 1.0), dxfattribs=attribs)
                counts[t] += 1
            elif t == "ARC":
                msp.add_arc((fval(e, "10"), fval(e, "20")), fval(e, "40", 1.0),
                            fval(e, "50", 0.0), fval(e, "51", 360.0), dxfattribs=attribs)
                counts[t] += 1
            elif t == "INSERT":
                name = val(e, "2")
                insert = (fval(e, "10"), fval(e, "20"))
                if name and name in doc.blocks:
                    msp.add_blockref(name, insert, dxfattribs={
                        **attribs, "xscale": fval(e, "41", 1.0), "yscale": fval(e, "42", 1.0),
                        "rotation": fval(e, "50", 0.0)})
                else:
                    msp.add_circle(insert, 60.0, dxfattribs=attribs)
                counts[t] += 1
            elif t == "HATCH":
                pts = [(float(x), float(y)) for x, y in zip(vals(e, "10"), vals(e, "20"))]
                if len(pts) > 3:
                    if pts[0] == (0.0, 0.0):
                        pts = pts[1:]
                    hatch = msp.add_hatch(color=8, dxfattribs=attribs)
                    hatch.set_solid_fill(color=8)
                    hatch.paths.add_polyline_path(pts, is_closed=True)
                    counts[t] += 1
            elif t == "DIMENSION":
                p2 = (fval(e, "13"), fval(e, "23"))
                p3 = (fval(e, "14"), fval(e, "24"))
                dp = (fval(e, "10"), fval(e, "20"))
                msp.add_line(p2, dp, dxfattribs=attribs)
                msp.add_line(p3, dp, dxfattribs=attribs)
                msp.add_text(val(e, "1", ""), height=120.0, dxfattribs={"layer": "S-DIM", "insert": (dp[0] + 50, dp[1] + 50)})
                counts["DIMENSION"] += 1
        except Exception:
            counts["skipped_" + t] += 1

    doc.saveas(str(output_dxf))
    report = {
        "input_dxf": str(input_dxf),
        "output_dxf": str(output_dxf),
        "repaired": True,
        "entity_counts": dict(counts),
        "layers": sorted(layer_defs),
        "blocks": sorted(blocks),
        "output_bytes": output_dxf.stat().st_size,
    }
    if report_path:
        Path(report_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input_dxf")
    ap.add_argument("--output", required=True)
    ap.add_argument("--report", default=None)
    args = ap.parse_args()
    print(json.dumps(repair(args.input_dxf, args.output, args.report), indent=2))


if __name__ == "__main__":
    main()
