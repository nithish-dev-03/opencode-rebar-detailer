---
name: verification
description: Read-only procedure for independently verifying generated CAD output integrity, source hash preservation, expected vs unexpected entity/layer changes, and artifact completeness
---

# Verification Skill

## Steps (Strictly Read-Only)
1. **Source preservation:** Recompute SHA-256 of the source file (`sha256sum`) and compare against `job_manifest.json`. Any mismatch is an immediate `BLOCKED` / `CRITICAL` failure.
2. **Output readability & audit:** Confirm the separate output file exists inside `output/`, opens cleanly, and check `audit_errors` (`0` expected). Report output SHA-256.
3. **Scoped change comparison (nuanced handle check):**
   - Do **not** treat every added or removed entity handle as an automatic failure.
   - Separate **expected** additions/replacements (e.g., generated `REBAR_DETAIL_<member>` block entities or scoped changes authorized in `generation_input.json`) from **unexpected** modelspace additions or deletions.
   - Flag any unexpected handle change as `FAILED`.
4. **Layer & resource checks:** Confirm generated entities use only mapped standard layers from `config.md` and capture any color/linetype mismatch warnings.
5. **Recovery & unsupported entities:** Carry forward every warning, recovery note, and unsupported/skipped entity from `repair_report.json` and `cad_inspection.json` — never hide or minimize them.
6. **Artifact completeness:** Verify expected JSON artifacts, logs, and output files exist inside the job directory.
7. Write `reports/verification_report.json` keeping these two statuses **distinct**:
   - `cad_integrity_status`: `PASSED` | `PASSED_WITH_WARNINGS` | `FAILED`
   - `engineering_approval_status`: `NOT_CERTIFIED_REQUIRES_ENGINEER_REVIEW`
8. Return a compact JSON envelope (`agent: "verification"`, `stage: "verification"`, `requires_human_review: true`).

## Restrictions
- Never edit, repair, re-save, delete, or overwrite source or generated CAD files.
- Never claim structural or engineering certification.
