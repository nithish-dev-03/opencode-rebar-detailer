# AutoCAD Automation Project Instructions

This project updates an EXISTING DXF or DWG drawing in place with a reinforcement detail
template block definition for the requested footing. No block reference/INSERT is created
or pasted into modelspace.

## Inputs from the user
- A PDF path (e.g. a structural/general arrangement PDF containing the Foundation Schedule).
- An existing drawing path: `.dwg` or `.dxf` (e.g. the current footing/column starters layout).
- A natural-language prompt that names the member (e.g. "create the detailed reinforcement template for F1").

## Cross-platform execution rules (Windows + Linux)
- **OpenCode instructions orchestrate workflows; Python handles cross-platform application logic.**
- Resolve and use ONLY the project virtual environment Python consistently for every command:
  - Windows: `.venv\Scripts\python.exe`
  - Linux / macOS: `.venv/bin/python`
- Never silently fall back to an unrelated global Python installation (`python`, `python3`, `py`, `pip`).
- Environment setup uses `uv` (`pyproject.toml` + `.python-version`), but do NOT auto-install packages (`uv sync`, `uv add`, `pip install`) during agent runs. If `.venv` or a dependency is missing, report the returned `setup_command` and stop.
- Run commands through the unified Python CLI (`<venv-python> -m rebar_detailer <command>`):
  - Environment diagnostics: `doctor`
  - Input & converter validation: `preflight`
  - Full workflow: `run`
  - Layer inspection: `layers`
- Never use Unix-only commands (`which`, `head`, `tail`, `grep`, `cat`) or Bash-only operators (`&&`, `||`, `2>/dev/null`) in PowerShell or shared commands. Pass one simple command per tool call.
- Never perform broad recursive filesystem or drive searches when a path is missing; ask the user for the exact path immediately.
- Do NOT retry deterministic failures (`ENVIRONMENT_NOT_READY`, `PYTHON_NOT_FOUND`, `DEPENDENCY_MISSING`, `INPUT_FILE_NOT_FOUND`, `INVALID_PDF`, `INVALID_DWG_DXF`, `CONVERTER_NOT_FOUND`, `CONVERSION_FAILED`). Stop immediately, report `error_code`, `message`, and `hint`, and ask the user to fix the prerequisite.

## Layer standard — mandatory before drawing or updating anything
- Read and follow `config.md` (project root). It defines the project's general layer format and is
  enforced by `.opencode/tools/layer_config.py` at the start of every edit.
- Every drawn entity must use the mapped layer from the **Object → Layer mapping** in `config.md`
  (e.g. concrete outlines → `Conc. Out line`, scheduled bars → `REBARS`, leaders → `Leader Lines`,
  title → `Text 5.0mm`, body/table text and schedule frame → `Text 2.5mm`, section concrete hatch → `Hatch`).
  The template block is a block definition only; no INSERT/block reference is created.
  Never create ad-hoc layers such as `REBAR_DETAIL_<member>` or `_TOP`.
- If a mapped layer already exists in the drawing, reuse its exact name and do NOT change its color/linetype
  (report differences as warnings). If missing, create it from the Color/ACI + Line Type in `config.md`
  (first row is the default for `UNSCHEDULEDREBARS`; linetype fallback is `Continuous` with a warning).
- If `config.md` is missing or invalid, stop — do not draw or update anything.

## Workflow
Follow this strict, low-overhead sequence (do not repeat completed environment checks in the same session):
1. Check environment once with `<venv-python> -m rebar_detailer doctor` (or go straight to step 2 if `.venv` is already verified in this session).
2. Run the unified pipeline (validates environment, resolves paths, validates PDF/DWG/DXF content signatures and ODA availability, runs readiness check, then generates brief or template):
   - Windows: `.venv\Scripts\python.exe -m rebar_detailer run --raw "<exact user message>"`
   - Linux: `.venv/bin/python -m rebar_detailer run --raw "<exact user message>"`
   - Or explicit flags: `<venv-python> -m rebar_detailer run --pdf "<pdf>" --drawing "<dxf-or-dwg>" --prompt "<prompt>"`
3. Check the structured JSON output:
   - If `ok` is `false` and `error_code` is set: stop immediately, do NOT retry, do NOT search for missing files, and present `error_code`, `message`, `hint` (and `setup_command` if present).
   - Otherwise inspect the mode fields below.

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
- Native DWG files are never passed directly to `ezdxf`. They are converted with ODA File Converter
  (directly on Windows; via private Xvfb on Linux/POSIX), edited as DXF in `.tmp/`, and converted
  back over the same DWG with a round-trip check.
- If the PDF schedule, cover, column, footprint, or reinforcement data is ambiguous/missing, flag it in `missing_data` and the final report; never fabricate values or substitute defaults.
- Verify the report fields `mode`, `build_template`, `ready_to_draw_manually`,
  `ready_to_build_template`, `missing_data` (and `manual_brief_path` / `manual_brief` in manual
  mode), `detail_options` (what optional wording/BBS was requested), `column_source`,
  `level_info`, `template_only`, `template_present_after_reload`, `template_entity_count`,
  `added_handles`, `removed_handles`, `layers_used`, `block_entity_layers_verified`,
  `timings`, and `counters`.
- In manual mode, give the user the complete detailed manual drawing brief (all confirmed
  data, explicit missing-data list, layers, step-by-step plan/section instructions and QA
  checklist) so a junior civil engineer can draw it without guessing.
- Scratch files, specs, reports and backups go under `.tmp/`. Keep the project root clean.
