---
description: Coordinate non-destructive footing reinforcement detailing across DWG/DXF drawings, PDF/Excel documents, approval gates, and independent verification
agent: orchestrator
subagent: false
---

User request and input paths:

$ARGUMENTS

Follow the project workflow defined in `AGENTS.md`, `config.md`, and `docs/architecture/`:

1. **Understand the request:** Parse the DWG/DXF drawing path, PDF/Excel document path(s), target member, and requested options. Read `config.md` (`build_template` flag and layer standard).
2. **Initialize a job:** Create an isolated job directory (`.tmp/jobs/<job_id>/` or current `.tmp/requests/<work-dir>/`), preserve unmodified copies of inputs, and record source SHA-256 hashes and actual source units.
3. **Inspect in parallel:** Delegate document extraction to `document` and CAD inspection to `cad`. If subagent delegation is unavailable on the active model, run the equivalent Python CLI stages sequentially.
4. **Consolidate results:** Compare compact JSON artifacts (`document_result.json`, `cad_inspection.json`) without pulling raw PDFs or full DXF entity lists into context.
5. **Resolve missing data & conflicts:** Present every missing value, conflict, unit mismatch, geometry ambiguity, or recovery warning with exact source references. Never guess or silently resolve conflicts.
6. **Check workflow mode & request authorization:**
   - If `build_template = false`: deliver the detailed manual drawing brief and stop (no CAD generation).
   - If `build_template = true`: request explicit user authorization bound to `job_id`, `source_hashes`, `generation_input_hash`, `approval_timestamp`, and `approval_scope`. **Never generate before approval.**
7. **Generate separately:** Delegate authorized generation to `cad` using the frozen approved input snapshot. Write exclusively to a separate output file — never overwrite the source drawing.
8. **Verify independently:** Delegate read-only verification to `verification` to check readability, audit status, source hash preservation, expected vs. unexpected entity/layer changes, and artifacts.
9. **Deliver final report:** Clearly separate `cad_integrity_status` from `engineering_approval_status` (`PRELIMINARY — requires qualified structural engineer review`). Include job path, output path, verification report, and any remaining warnings or limitations.
