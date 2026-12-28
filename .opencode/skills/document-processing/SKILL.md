---
name: document-processing
description: Procedure for extracting structural schedule and BBS data from PDF and Excel files with page/sheet/row/cell provenance, source units, and missing/conflict reporting
---

# Document Processing Skill

## Steps
1. Verify input file path(s) exist inside the job's preserved `input/documents/` directory and record each file's SHA-256 hash.
2. Run deterministic Python extraction rather than manually parsing full files in context:
   - PDF: `python3 .opencode/tools/extract_inputs.py "<pdf-path>"`
   - Excel (planned Phase 4 `openpyxl` CLI): if unavailable, report `FAILED` explicitly instead of transcribing large sheets manually.
3. Record provenance for every extracted value:
   - PDF: file name, page number, and line/table context when available.
   - Excel: file name, sheet name, row, and cell coordinate (e.g., `Schedule!C5`).
4. Preserve **actual source units** (mm, m, cm, in, kg/m, etc.). Do not assume millimetres; any conversion must record original value, original unit, converted value, target unit, and factor.
5. Classify every required field using exact provenance values:
   - `EXTRACTED`, `INFERRED`, `UNVERIFIED`, `APPROVED`, `MISSING`, or `CONFLICTING`.
6. Flag blank cells, unparseable bar tokens, missing cover/spacing, unconfirmed top-bar cells, and conflicting rows across documents. **Never** copy values from adjacent columns or substitute defaults.
7. Write full results to `artifacts/document_result.json` and return only a compact JSON envelope (`status`: `COMPLETED` | `PARTIAL` | `NEEDS_INPUT` | `CONFLICT` | `FAILED`).

## Restrictions
- Never modify source PDF or Excel files.
- Never silently pick one side of a conflict.
- Never invent BBS mark numbers, cover values, or engineering rules.
