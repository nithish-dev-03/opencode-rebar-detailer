---
description: Update an existing DXF/DWG in place with a reinforcement detail template block definition (REBAR_DETAIL_<member>) using a PDF schedule, the user's prompt and config.md; controlled by the build_template flag (manual drawing brief or template build), with no block reference/INSERT created or pasted
agent: build
---
User message and file paths:

`$ARGUMENTS`

Before drawing or updating anything: read `config.md` at the project root (general layer format
from `/home/m269/Pictures/Screenshot 2026-12-22 201747.png`). Every object must use its mapped
standard layer; never create ad-hoc layers such as `REBAR_DETAIL_<member>`.

Mode control — read the `build_template` flag under **Workflow settings** in `config.md`:
- `build_template = false` (manual mode, default): the pipeline must NOT modify the drawing or
  create a template. It produces a detailed manual drawing brief for a junior civil engineer
  containing all confirmed dimensions/reinforcement, a prominent missing-data list, the exact
  layer table, step-by-step plan and section drawing instructions, derived conventions to verify,
  and a QA checklist. Present that full brief to the user (read `manual_brief_path` /
  `manual_brief`), and clearly state any missing data first so nothing is guessed.
- `build_template = true` (template mode): the pipeline first runs a data-readiness check.
  - If required data is missing (`status = blocked_missing_data`, `ok = false`), the drawing is
    NOT edited. Report every missing item from `missing_data` / `missing_required_for_template`
    with the reason and how to supply it. Never fabricate cover, spacing, column geometry, top
    reinforcement, levels, marks or any other value.
  - If complete, it saves/replaces only the embedded block definition `REBAR_DETAIL_<member>`.
    Never create, move, or paste a block reference/INSERT into modelspace.

Output style (template mode): default is **just the reinforcement diagram and its dimensions**
saved as the embedded block definition/template `REBAR_DETAIL_<member>` (plan + section with
concrete/column outlines, cover line, schematic bars with hooks/dots, U-bar shape sketches, bar
call-outs, level wording from the drawing/prompt, real `DIMENSION` entities on the mapped `DIM`
layer, titles and scale). Do NOT add notes, assumptions, subtitle, header/source text or a BBS
table unless the user message explicitly asks for them (notes/assumptions/wordings/remarks/
explain/subtitle; or BBS/bar bending schedule). Call-outs use `N-Tdia-mark-spacing B1` only when
a real BBS mark exists in the PDF, otherwise `N-Tdia-spacing B1`. Never fabricate levels, marks
or cover values.

Workflow:
1. Run the pipeline with the exact user message:
   `python3 .opencode/tools/request_pipeline.py --raw "<user message with PDF path, DXF/DWG path and prompt>"`
   Or with parsed arguments:
   `python3 .opencode/tools/request_pipeline.py --pdf "<pdf>" --drawing "<dxf-or-dwg>" --prompt "<prompt>"`
2. Inspect the JSON summary:
   - Common: `ok`, `status`, `mode`, `build_template`, `original_sha256`, `original_modified`,
     `repair_status`, `preservation_status`, `geometry_match_status`, `geometry_confidence`,
     `selected_geometry_handle`, `dimension_validation`, `rule_set_id`, `rule_set_version`,
     `output_mode`, `requires_engineer_review`, `ready_to_draw_manually`,
     `ready_to_build_template`, `missing_data` (each with reason/how_to_supply/severity),
     `missing_required_for_template`, `assumptions`, `work_dir`, `output_path`.
   - Manual mode (`mode = manual_brief`): `drawing_modified = false`,
     `manual_brief_path` / `manual_brief` contain the full step-by-step brief. Present it
     clearly to the user, starting with missing/unconfirmed items.
   - Template mode (`mode = template_build`):
     * Blocked (`status = blocked_missing_data`): report missing data and how to supply it;
       confirm the drawing was not modified.
     * Built (`status = template_built`, `ok = true`): verify the SAME drawing path was updated
       (no new DXF/DWG created), `template_only = true`, `template_present_after_reload = true`,
       `template_entity_count > 0`, `added_handles` and `removed_handles` are both empty,
       `audit_errors = 0`, `layer_config` points to `config.md`, `layers_used` and
       `block_entity_layers_verified` contain only mapped standard layers, and review
       `layers_created` / `layers_removed` / `layer_warnings`, `detail_options`,
       `column_source` and `level_info` (values reused from drawing/prompt, never fabricated).
3. If parsing fails, inspect without editing:
   - `python3 .opencode/tools/layer_config.py`
   - `python3 .opencode/tools/resolve_request.py --raw "<user message>"`
   - `python3 .opencode/tools/extract_inputs.py "<pdf>"`
   - read `.tmp/requests/<work-dir>/spec.json`, `readiness.json`, `drawing_inspection.json`,
     `manual_brief.md` and `summary.json`
   Never fabricate missing values.
4. Report concisely:
   - Manual mode: give the complete manual drawing brief (all data needed to draw plan/section
     perfectly), state missing data prominently, and confirm the drawing was not modified.
   - Template mode: updated drawing path/format, member, template block name/entity count,
     extracted geometry and reinforcement, output mode, layers used/created/removed and warnings,
     backup path, assumptions/flagged ambiguities, and validation (`ok`, audit errors, modelspace
     unchanged). Do not dump verbose notes/BBS into the drawing or the reply when the user asked
     for the diagram only.
