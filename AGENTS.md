# AutoCAD Automation Project Instructions

This project updates an EXISTING DXF or DWG drawing in place with a reinforcement detail grouped next to the requested footing.

## Inputs from the user
- A PDF path (e.g. a structural/general arrangement PDF containing the Foundation Schedule).
- An existing drawing path: `.dwg` or `.dxf` (e.g. the current footing/column starters layout).
- A natural-language prompt that names the member (e.g. "add the detailed reinforcement diagram for F1 near its footing plan").

## Layer standard — mandatory before drawing or updating anything
- Read and follow `config.md` (project root). It is generated from the screenshot standard
  `/home/m269/Pictures/Screenshot 2026-12-22 201747.png` ("General layer format.") and is enforced by
  `.opencode/tools/layer_config.py` at the start of every edit.
- Every drawn entity must use the mapped layer from the **Object → Layer mapping** in `config.md`
  (e.g. concrete outlines → `Conc. Out line`, scheduled bars → `REBARS`, leaders → `Leader Lines`,
  title → `Text 5.0mm`, body/table text and schedule frame → `Text 2.5mm`, section concrete hatch → `Hatch`,
  block reference → `REBARS`). Never create ad-hoc layers such as `REBAR_DETAIL_<member>` or `_TOP`.
- If a mapped layer already exists in the drawing, reuse its exact name and do NOT change its color/linetype
  (report differences as warnings). If missing, create it from the Color/ACI + Line Type in `config.md`
  (first row is the default for `UNSCHEDULEDREBARS`; linetype fallback is `Continuous` with a warning).
- If `config.md` is missing or invalid, stop — do not draw or update anything.

## Workflow
- Run `python3 .opencode/tools/request_pipeline.py --raw "<exact user message>"`.
- Never create a new DXF/DWG deliverable and never modify files other than the supplied drawing. The supplied drawing is updated in place; the original is backed up under `.tmp/backups/`.
- Only the requested member's `REBAR_DETAIL_<member>` block and its block reference are added/updated. All other entities must stay untouched (`removed_handles` empty).
- Place the detail block adjacent to the detected footing (not elsewhere on the sheet), grouped as one block on the configured standard layers.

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
- If the PDF schedule, cover, or footprint is ambiguous/missing, flag it in `assumptions` and the final report; do not fabricate values.
- Verify the report fields `detail_options` (what optional wording/BBS was requested), `column_source`,
  `level_info`, `placement_collisions`, `layers_used` and `block_entity_layers_verified`.
- Scratch files, specs, reports and backups go under `.tmp/`. Keep the project root clean.
