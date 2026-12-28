# AutoCAD Automation Project Instructions

This project updates an EXISTING DXF or DWG drawing in place with a reinforcement detail
template block definition for the requested footing. No block reference/INSERT is created
or pasted into modelspace.

## Inputs from the user
- A PDF path (e.g. a structural/general arrangement PDF containing the Foundation Schedule).
- An existing drawing path: `.dwg` or `.dxf` (e.g. the current footing/column starters layout).
- A natural-language prompt that names the member (e.g. "create the detailed reinforcement template for F1").

## Layer standard — mandatory before drawing or updating anything
- Read and follow `config.md` (project root). It is generated from the screenshot standard
  `/home/m269/Pictures/Screenshot 2026-12-22 201747.png` ("General layer format.") and is enforced by
  `.opencode/tools/layer_config.py` at the start of every edit.
- Every drawn entity must use the mapped layer from the **Object → Layer mapping** in `config.md`
  (e.g. concrete outlines → `Conc. Out line`, scheduled bars → `REBARS`, leaders → `Leader Lines`,
  title → `Text 5.0mm`, body/table text and schedule frame → `Text 2.5mm`, section concrete hatch → `Hatch`).
  The template block is a block definition only; no INSERT/block reference is created.
  Never create ad-hoc layers such as `REBAR_DETAIL_<member>` or `_TOP`.
- If a mapped layer already exists in the drawing, reuse its exact name and do NOT change its color/linetype
  (report differences as warnings). If missing, create it from the Color/ACI + Line Type in `config.md`
  (first row is the default for `UNSCHEDULEDREBARS`; linetype fallback is `Continuous` with a warning).
- If `config.md` is missing or invalid, stop — do not draw or update anything.

## Safety Architecture (mandatory)
- **Non-destructive DXF repair:** Never overwrite the original DXF/DWG during repair or by default in template mode. `.opencode/tools/dxf_repair_service.py` preserves `original_sha256`, writes working copies under `<work-dir>/input/`, `<work-dir>/working/`, and emits `<work-dir>/reports/repair_report.json`. Overwriting the source requires explicit `--allow-overwrite-source` AND must never happen after repair.
- **Geometry matching:** `.opencode/tools/geometry_matching_service.py` handles candidate discovery (including rotated polylines, `POLYLINE`, 4-`LINE` loops, `INSERT`/nested blocks), oriented dimension validation, confidence scoring, and ambiguity detection. Stop generation on `AMBIGUOUS`, `DIMENSION_MISMATCH`, `INVALID_GEOMETRY`, or `NO_MATCH`.
- **Engineering rule management:** All engineering formulas and drafting conventions live in `.opencode/engineering/` (`default_rules.yaml`, `models.py`, `rules.py`, `rule_registry.py`, `footing_rules.py`, `reinforcement_calculations.py`, `validation.py`). Never hide constants or fallback defaults in CAD rendering functions. Outputs remain `PRELIMINARY` / `requires_engineer_review: true` unless signed off by a qualified structural engineer; `DETAILED` mode blocks on unapproved rules or missing inputs.

## Workflow
- The `build_template` flag under **Workflow settings** in `config.md` controls the mode:
  - `false` (default): run the pre-build readiness check and generate a detailed manual
    drawing brief for a junior civil engineer. Do NOT modify the drawing and do NOT build
    a template.
  - `true`: run the pre-build readiness check first. If any required data is missing,
    stop before touching the drawing and state exactly what data is missing and how to
    supply it. Only when readiness passes, create/update the template block definition.
- Never fabricate missing values. Cover has no default; spacing has no default; the
  column must come from the drawing's COL/S-COLS outline (no proportional default);
  missing top-bar cells must be confirmed, not assumed to be none; missing levels/BBS
  marks remain absent and are flagged.
- Run `python3 .opencode/tools/request_pipeline.py --raw "<exact user message>"`.
- Never create a new DXF/DWG deliverable and never modify files other than the supplied drawing. In template mode the supplied drawing is updated in place and the original is backed up under `.tmp/backups/`.
- Only the requested member's `REBAR_DETAIL_<member>` block definition is added/updated.
  No block reference/INSERT is created, moved, or removed. All modelspace entities must stay
  untouched (`added_handles` and `removed_handles` empty).
- Save the detail as an embedded template block inside the supplied drawing; do not paste or
  insert a block reference anywhere on the sheet.
- Manual mode writes `spec.json`, `readiness.json`, `drawing_inspection.json`,
  `manual_brief.md` and `manual_brief.json` under `.tmp/requests/<work-dir>/` and leaves
  the drawing untouched.

## Output style — default is diagram + dimensions only
- Default output must match the `needed.png` / expected reference detail: **just the reinforcement
  diagram and its dimensions**. Do NOT add notes, assumptions, a subtitle, header/source text, a bar
  bending schedule (BBS) table, or verbose wording unless the user's message explicitly asks for it.
- Default block contents:
  - Plan: concrete outline, cover offset line, detected column outline + hatch, one representative
    schematic bar per direction with hooks/dots (not a full grid), real plan dimensions as `DIMENSION`
    entities, elevation marker with the member's T.O.F/thickness wording (taken from the drawing or
    prompt, never fabricated), bar call-outs with underlined leaders, compact U-bar shape sketches
    (clear span below, leg values rotated either side), section marks, title and scale.
  - Section: concrete outline, column stub, U-bars + transverse bar dots, real thickness/width/column
    dimensions as `DIMENSION` entities, cover annotation, T.O.F marker (only if a value exists),
    bar call-outs with underlined leaders, title and scale.
- Prompt-gated extras (off by default; include only when the user message asks for them):
  - Notes / assumptions / subtitle: only when the message mentions notes, assumptions, remarks,
    comments, wordings, verbose/explain, subtitle, or explicitly asks to add/include/show text.
  - Bar bending schedule table: only when the message mentions BBS / bar bending schedule / bending
    schedule / bar schedule.
  - Plan-only output: when the message says plan only / no section.
- Bar call-out wording: `N-Tdia-mark-spacing B1` only when a real BBS mark number is found in the
  supplied PDF; otherwise use `N-Tdia-spacing B1` (position tag only) and never invent mark numbers.
- Dimensions must be real DXF `DIMENSION` entities on the mapped `dimension` layer (`DIM` in
  `config.md`), not exploded lines/text. Reuse existing mapped layers unchanged and report property
  warnings.
- DWG files are converted with the ODA File Converter + Xvfb (installed under `~/.local/opt`), edited as DXF in `.tmp/`, and converted back over the same DWG; verify with a round-trip check.
- If the PDF schedule, cover, column, footprint, or reinforcement data is ambiguous/missing, flag it in `missing_data` and the final report; never fabricate values or substitute defaults.
- Verify the report fields `mode`, `build_template`, `ready_to_draw_manually`,
  `ready_to_build_template`, `missing_data` (and `manual_brief_path` / `manual_brief` in manual
  mode), `detail_options` (what optional wording/BBS was requested), `column_source`,
  `level_info`, `template_only`, `template_present_after_reload`, `template_entity_count`,
  `added_handles`, `removed_handles`, `layers_used` and `block_entity_layers_verified`.
- In manual mode, give the user the complete detailed manual drawing brief (all confirmed
  data, explicit missing-data list, layers, step-by-step plan/section instructions and QA
  checklist) so a junior civil engineer can draw it without guessing.
- Scratch files, specs, reports and backups go under `.tmp/`. Keep the project root clean.
