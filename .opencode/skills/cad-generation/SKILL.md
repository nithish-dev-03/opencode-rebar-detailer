---
name: cad-generation
description: Procedure for executing authorized, deterministic CAD reinforcement detail generation into a separate output file while preserving the source drawing
---

# CAD Generation Skill

## Preconditions (Hard Gate)
Do **not** run generation unless **all** conditions hold:
1. `config.md` exists, is valid, and has `build_template = true`.
2. `artifacts/generation_input.json` exists and contains an explicit structured approval record binding:
   - `job_id`
   - `source_hashes`
   - `generation_input_hash`
   - `approval_timestamp`
   - `approval_scope`
   *(A bare boolean flag alone is insufficient.)*
3. All required inputs, units, conflicts, ambiguous geometry matches, and recovery warnings have been explicitly resolved or acknowledged.
4. Only explicitly supplied and approved engineering rules are referenced — no invented structural rules.

## Steps
1. Verify source file SHA-256 matches `job_manifest.json` before starting.
2. Confirm the output path points to a **separate file** inside `output/` (never equal to `input/source.*` or the user's original path).
3. Run the deterministic Python generator reading validated values directly from `generation_input.json` (do not manually re-type numeric values from prose).
   - Map every entity to its standard layer from `config.md`; reuse existing layers unchanged and report property warnings.
   - Save the detail block using real `DIMENSION` entities and only prompt-gated optional sections (BBS/notes/subtitle).
   - Preserve all non-target drawing content.
4. For `.dwg` deliverables, convert the separate working DXF to `output/<stem>_<member>_detail.dwg` and confirm round-trip readability.
5. Re-compute the source file SHA-256 after generation and confirm it is unchanged.
6. Return a compact JSON envelope (`status`: `COMPLETED` | `PARTIAL` | `BLOCKED` | `FAILED`) pointing to the output path and generation report.

## Restrictions
- Never overwrite the source drawing.
- Never execute generation before structured human approval.
- Never run on unapproved rules for construction-ready output.
- Never substitute defaults for missing cover, spacing, column, levels, or bar marks.
