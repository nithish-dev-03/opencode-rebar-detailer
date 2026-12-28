---
description: Update an existing DXF/DWG in place with a reinforcement detail template block definition (REBAR_DETAIL_<member>) using a PDF schedule, the user's prompt and config.md; cross-platform via .venv + python -m rebar_detailer; controlled by build_template flag with no INSERT created or pasted
agent: build
---
User message and file paths:

`$ARGUMENTS`

## Cross-platform execution rules (Windows + Linux)
- Use the project virtual environment Python consistently:
  - Windows: `.venv\Scripts\python.exe`
  - Linux / macOS: `.venv/bin/python`
- Never fall back silently to global Python and never auto-install packages during a run.
- Do NOT use Unix-only commands (`which`, `head`, `tail`, `grep`, `cat`) or Bash-only operators (`&&`, `||`, `2>/dev/null`). Run one simple Python CLI command per call.
- Native DWG files must NEVER be passed directly to `ezdxf`. ODA File Converter availability is checked before conversion (no Xvfb required on Windows; private Xvfb on Linux/POSIX).
- If any deterministic failure occurs (`ENVIRONMENT_NOT_READY`, `PYTHON_NOT_FOUND`, `DEPENDENCY_MISSING`, `INPUT_FILE_NOT_FOUND`, `INVALID_PDF`, `INVALID_DWG_DXF`, `CONVERTER_NOT_FOUND`, `CONVERSION_FAILED`), **STOP immediately**: do not retry, do not search unrelated folders or drives, and report `error_code`, `message`, `hint`, and `setup_command` (if present).

Before drawing or updating anything: read `config.md` at the project root. Every object must use its
mapped standard layer; never create ad-hoc layers such as `REBAR_DETAIL_<member>`.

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

Workflow (strict low-overhead sequence):
1. Run the unified CLI once with the project venv interpreter (checks environment, resolves paths, validates PDF/DWG/DXF content signatures and ODA availability, runs readiness check, executes pipeline):
   - Windows: `.venv\Scripts\python.exe -m rebar_detailer run --raw "<user message with PDF path, DXF/DWG path and prompt>"`
   - Linux: `.venv/bin/python -m rebar_detailer run --raw "<user message with PDF path, DXF/DWG path and prompt>"`
   - Or explicit flags: `<venv-python> -m rebar_detailer run --pdf "<pdf>" --drawing "<dxf-or-dwg>" --prompt "<prompt>"`
2. Inspect the JSON output:
   - If `error_code` is non-null (`ok = false`): STOP immediately and report `error_code`, `message`, `hint`, and `setup_command` (if present). Do not retry or search drives.
   - Common: `ok`, `status`, `mode`, `build_template`, `ready_to_draw_manually`,
     `ready_to_build_template`, `missing_data` (each with reason/how_to_supply/severity),
     `missing_required_for_template`, `assumptions`, `timings`, `counters`, `work_dir`.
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
3. Only if diagnostics are specifically needed, run read-only checks (without editing):
   - `<venv-python> -m rebar_detailer doctor`
   - `<venv-python> -m rebar_detailer layers`
   - `<venv-python> -m rebar_detailer resolve --raw "<user message>"`
   - `<venv-python> -m rebar_detailer preflight --pdf "<pdf>" --drawing "<dxf-or-dwg>"`
   Never fabricate missing values.
4. Report concisely:
   - Manual mode: give the complete manual drawing brief (all data needed to draw plan/section
     perfectly), state missing data prominently, and confirm the drawing was not modified.
   - Template mode: updated drawing path/format, member, template block name/entity count,
     extracted geometry and reinforcement, output mode, layers used/created/removed and warnings,
     backup path, assumptions/flagged ambiguities, timings/counters, and validation (`ok`, audit
     errors, modelspace unchanged). Do not dump verbose notes/BBS into the drawing or the reply
     when the user asked for the diagram only.
