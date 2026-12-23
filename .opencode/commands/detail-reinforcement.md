---
description: Update an existing DXF/DWG in place with a reinforcement detail grouped near the requested footing using a PDF schedule, the user's prompt and the layer standard in config.md
agent: build
---
User message and file paths:

`$ARGUMENTS`

Before drawing or updating anything: read `config.md` at the project root (general layer format
from `/home/m269/Pictures/Screenshot 2026-12-22 201747.png`). Every object must use its mapped
standard layer; never create ad-hoc layers such as `REBAR_DETAIL_<member>`.

Output style: default is **just the diagram and its dimensions** (like `needed.png` / the expected
reference detail): plan + section with concrete/column outlines, cover line, schematic bars with
hooks/dots, U-bar shape sketches, bar call-outs, level wording from the drawing, real `DIMENSION`
entities on the mapped `DIM` layer, titles and scale. Do NOT add notes, assumptions, subtitle,
header/source text or a BBS table unless the user message explicitly asks for them (notes/assumptions/
wordings/remarks/explain/subtitle; or BBS/bar bending schedule). Call-outs use `N-Tdia-mark-spacing B1`
only when a real BBS mark exists in the PDF, otherwise `N-Tdia-spacing B1`. Never fabricate levels,
marks or cover values.

Workflow:
1. Run the in-place pipeline with the exact user message:
   `python3 .opencode/tools/request_pipeline.py --raw "<user message with PDF path, DXF/DWG path and prompt>"`
   Or with parsed arguments:
   `python3 .opencode/tools/request_pipeline.py --pdf "<pdf>" --drawing "<dxf-or-dwg>" --prompt "<prompt>"`
2. Verify the JSON summary: `ok` is true, the SAME drawing path was updated (no new DXF/DWG
   created), the detail block is placed near the footing (`placement` = `near-member`),
   `removed_handles` is empty, `audit_errors` = 0, `layer_config` points to `config.md`,
   `layers_used` contains only mapped standard layers, `block_entity_layers_verified` matches it, and
   `layers_created` / `layers_removed` / `layer_warnings` are reviewed. Check `detail_options` shows
   notes/BBS disabled unless the prompt explicitly requested them, and review `column_source` and
   `level_info` (values reused from the drawing/prompt, never fabricated).
3. If parsing fails, inspect without editing:
   - `python3 .opencode/tools/layer_config.py`
   - `python3 .opencode/tools/resolve_request.py --raw "<user message>"`
   - `python3 .opencode/tools/extract_inputs.py "<pdf>"`
   - read `.tmp/requests/<work-dir>/spec.json` and `summary.json`
   Never fabricate missing values; keep assumptions flagged.
4. Report concisely: updated drawing path/format, member, extracted geometry and reinforcement,
   block/insert position relative to the footing, output mode (`detail_options` — diagram only unless
   requested otherwise), layers used/created/removed and layer warnings, backup path, assumptions/
   flagged ambiguities, and validation (`ok`, audit errors, unchanged entities). Do not dump verbose
   notes/BBS into the drawing or the reply when the user asked for the diagram only.
