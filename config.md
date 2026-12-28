# General Layer Format — Drawing Configuration

Source standard: `/home/m269/Pictures/Screenshot 2026-12-22 201747.png` ("General layer format.").

This file is the single source of truth for layers. **Before drawing or updating anything,
the tools read this file** (`.opencode/tools/layer_config.py`). Every drawn object must be
placed on the layer mapped under **Object → Layer mapping** below; do not create ad-hoc
layers (such as `REBAR_DETAIL_<member>` or `_TOP` layers) for entities.

## Workflow settings

| Setting | Value | Description |
| --- | --- | --- |
| build_template | false | Set to true: run the data-readiness check, then build/update the embedded REBAR_DETAIL_<member> block into a separate output file only if preflight/repair, geometry matching, engineering validation, and readiness checks all pass. Set to false: do not edit the drawing; generate a detailed manual drawing brief with every missing value clearly flagged. |

## Hardened Safety & Rule Standards

- **Non-destructive repair & output:** Source DXF/DWG files are NEVER overwritten automatically. Repair/recovery uses `.opencode/tools/dxf_repair_service.py` on a separate working copy with SHA-256 verification and before/after preservation auditing (`VALID`, `RECOVERABLE`, `REPAIRED`, `PARTIALLY_RECOVERED`, `INVALID`, `RECOVERY_FAILED`). Overwriting the source drawing requires explicit `--allow-overwrite-source` opt-in and is blocked if repair was performed.
- **Geometry matching:** `.opencode/tools/geometry_matching_service.py` scores candidates (`LWPOLYLINE`, `POLYLINE`, 4-`LINE` loops, rotated geometry, `INSERT`/nested blocks) using configurable weights, minimum confidence (`0.65`), ambiguity gap (`0.08`), and dimension tolerance (`5%`). Ambiguous or mismatched geometry stops template generation.
- **Engineering rules:** Centralized versioned rules live in `.opencode/engineering/default_rules.yaml` (`footing_reinforcement_default` v`1.0.0`, status `requires_engineer_approval`). Output modes are `PRELIMINARY` (default), `SCHEMATIC`, and `DETAILED`; `DETAILED` mode blocks on any missing input or unapproved rule.

## Rules

1. If a mapped layer already exists in the target drawing, reuse its exact layer name
   (matching is case/punctuation-insensitive and also checks the "Also matches" aliases).
   Do **not** recolor or redefine an existing layer; property differences are reported as
   warnings so unrelated drawing appearance is not changed.
2. If the mapped layer is missing, create it using the first matching row's Color/ACI and
   Line Type from the layer table. If a requested linetype is unavailable in the drawing,
   fall back to `Continuous` and report a warning.
3. For `UNSCHEDULEDREBARS`, the four rows below are allowed variants of the same layer
   (a drawing can define only one). When creating it fresh, use the first row
   (`cyan` / `DOT`).
4. The detail block **name** may remain `REBAR_DETAIL_<member>`; it is saved as an
   embedded block definition (template) whose contents are drawn on the mapped
   standard layers. Do not create or move a block reference/INSERT for it.
5. **Workflow flag (`build_template` under Workflow settings):**
   - `true`: run the pre-build data-readiness check first; build/update the template
     only when every required value is present. If any required value is missing,
     stop before editing the drawing and list exactly what is missing.
   - `false`: do not modify the drawing; generate a detailed manual drawing brief
     (with step-by-step plan/section instructions, layer table, reinforcement data
     and every missing value clearly flagged).
   - Never fill missing values with guessed defaults (cover, column, spacing, top
     bars, levels, BBS marks, etc.). State what is missing and how to supply it.

## Layer table

| Layer Name | Color | ACI | Line Type | Also matches |
| --- | --- | --- | --- | --- |
| Cover | Magenta | 6 | Continuous | - |
| Conc. Out line | Yellow | 2 | Continuous | - |
| Conc. Hid. line | White | 7 | Hidden | - |
| Grid line | 8 | 8 | Center | - |
| Grid Circle | Yellow | 2 | Continuous | - |
| Grid Text 3.5mm | Green | 3 | Continuous | Grid Text-3.5mm |
| Leader Lines | Red | 1 | Continuous | - |
| REBARS | Cyan | 4 | Continuous | - |
| Non Rebar | Blue | 5 | Hidden | - |
| Section Mark | Red | 1 | Continuous | - |
| Elevation Mark | Red | 1 | Continuous | - |
| Text Scale 2.5 | Blue | 5 | Continuous | - |
| Void | 9 | 9 | Hidden | - |
| Break line | Red | 1 | Break Line | Break lines |
| Hatch | 253 | 253 | Continuous | - |
| DIM | Red | 1 | Continuous | Dimensions |
| Kicker | 8 | 8 | Phantom | - |
| Text 5.0mm | Green | 3 | Continuous | - |
| Text 2.5mm | Yellow | 2 | Continuous | - |
| Rev Cloud | Red | 1 | Continuous | Revclouds |
| Detail | White | 7 | Phantom | Detail line |
| CJ | 8 | 8 | Zig Zag | - |
| Match line | Blue | 5 | Phantom | - |
| UNSCHEDULEDREBARS | cyan | 4 | DOT | - |
| UNSCHEDULEDREBARS | White | 7 | Continuous | - |
| UNSCHEDULEDREBARS | Green | 3 | Continuous | - |
| UNSCHEDULEDREBARS | Blue | 5 | Continuous | - |

Notes:
- `Break Line` is not a standard AutoCAD linetype; if that layer must be created and the
  linetype is unavailable, create it with `Continuous` and report a warning.
- The screenshot's `Conc. Out line` (Yellow) / `Conc. Hid. line` (White) are the target
  standard. Some existing drawings already define these layers with Green; reuse the
  existing layer unchanged and report the difference rather than altering the drawing.

## Object → Layer mapping

| Object | Layer | Notes |
| --- | --- | --- |
| concrete_outline | Conc. Out line | Visible concrete/footing outline in plan and section |
| concrete_hidden | Conc. Hid. line | Hidden concrete edges |
| scheduled_rebar | REBARS | All schedule-driven reinforcement (bottom and top bars) |
| unscheduled_rebar | UNSCHEDULEDREBARS | Extra/unscheduled bars only (not used when the schedule defines all bars) |
| leader | Leader Lines | Callout leader lines and ticks |
| title_text | Text 5.0mm | Detail title (125 mm tall when the plan label is 250 mm at 1:25) |
| body_text | Text 2.5mm | Bar call-outs, bar-shape dimensions, level note text, optional notes |
| dimension | DIM | Footing plan/section dimension lines, arrows and numbers |
| schedule_text | Text 2.5mm | BBS table text |
| schedule_frame | Text 2.5mm | BBS table border/grid (continuous annotation linework) |
| concrete_hatch | Hatch | Concrete section hatch |
| detail_frame | Detail | Detail boundary/linework (alias Detail line) |
| cover | Cover | Cover lines |
| scale_text | Text Scale 2.5 | Scale labels |
| section_mark | Section Mark | Section symbols |
| elevation_mark | Elevation Mark | Elevation symbols |
| grid_line | Grid line | Grid lines |
| grid_circle | Grid Circle | Grid bubbles |
| grid_text | Grid Text 3.5mm | Grid bubble text |
| non_rebar | Non Rebar | Non-rebar geometry |
| void | Void | Voids |
| break_line | Break line | Break lines |
| kicker | Kicker | Kicker lines |
| rev_cloud | Rev Cloud | Revision clouds |
| match_line | Match line | Match lines |
| cj | CJ | Construction joints |
