---
name: cad-inspection
description: Procedure for read-only DWG/DXF inspection, working-copy conversion, non-destructive recovery reporting, layer/block/entity metadata, geometry analysis, and unsupported entity flagging
---

# CAD Inspection Skill

## Steps
1. Confirm source drawing exists under `input/source.<ext>` and record its SHA-256 hash before any operation.
2. For `.dwg` files, convert an isolated working copy to `.dxf` under `working/` using `python3 .opencode/tools/convert_dwg.py "<source.dwg>" --output "<working/source.dxf>"`. Never write conversion output over the source path.
3. Load and verify layer mappings from `config.md` via `python3 .opencode/tools/layer_config.py`.
4. If the DXF fails normal loading, run recovery/repair **only on a separate working copy** (`working/repaired.dxf`) and record `repair_report.json`.
   - **Critical:** A successful recovery does **not** automatically mean the drawing is safe. Record recovery method, warnings, missing/modified items, and unsupported entities, and return `PARTIAL` so human review occurs.
5. Inspect and summarize without dumping full raw entity lists into LLM context:
   - DXF version and actual drawing units (`$INSUNITS` — never assume mm).
   - Layers (presence vs. `config.md`, color/linetype mismatches as warnings).
   - Blocks and entity counts grouped by DXF type.
   - Paperspace layouts and unsupported/proxy entity counts and handles.
   - Target member label, candidate footprints (including rotated or block-based geometry), detected dimensions with units, column outline, and T.O.F/thickness wording.
6. If multiple candidates are plausible, dimensions disagree, or required geometry is missing, return `NEEDS_INPUT` with candidate details (handle, layer, dimensions, reasons).
7. Write full findings to `artifacts/cad_inspection.json` and return only a compact JSON envelope.

## Restrictions
- Never modify or overwrite the original DWG/DXF.
- Never silently discard unsupported entities or proxy objects.
- Never invent a default column outline, T.O.F level, or drawing scale.
