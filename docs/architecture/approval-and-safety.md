# Approval and Safety Policy

## Core Safety Rules

1. **Source protection:** Never overwrite the original DWG/DXF or source PDF/Excel. Always use isolated working copies (`working/`) and separate output files (`output/`). Check source SHA-256 before **and** after generation.
2. **No silent loss:** Never silently discard unsupported CAD entities, proxy objects, layouts, styles, or recovery warnings.
3. **No fabrication:** Never invent missing dimensions, cover, spacing, top reinforcement, levels, BBS marks, or structural rules.
4. **Approved rules only:** Python may execute only explicitly supplied and approved engineering rules. Do not invent or silently substitute structural engineering rules.
5. **Recovery ≠ safety:** A successful recovery (`ezdxf.recover` or reconstruction) does **not** automatically prove drawing safety. Preserve recovery details, unsupported entities, and warnings for human review.
6. **Verification ≠ certification:** CAD integrity verification never constitutes structural engineering approval. Every output remains `PRELIMINARY` / `NOT_CERTIFIED_REQUIRES_ENGINEER_REVIEW` until signed off by a qualified structural engineer.

## Mandatory Approval Gates

| Gate | Type | Condition to Proceed |
| --- | --- | --- |
| 1. Input integrity | Automatic (Python) | All required files exist, are readable, copied to `input/`, and hashed |
| 2. Document & CAD inspection | Automatic (Python) | Extraction/inspection completed without fatal crash; DXF not `INVALID` / `RECOVERY_FAILED` |
| 3. Missing data, conflicts & recovery warnings | **Human required** | Every blocking missing input, conflict, ambiguous geometry match, or partial recovery is explicitly resolved/acknowledged |
| 4. Generation authorization | **Human required** | Structured approval record present in `generation_input.json` binding `job_id`, `source_hashes`, `generation_input_hash`, `approval_timestamp`, and `approval_scope` |
| 5. CAD generation | Automatic (Python) | Writes only to separate `output/` path; re-hashes source after save |
| 6. Independent verification | Automatic (`verification` agent) | Read-only check of readability, `audit_errors`, source hash preservation, expected vs. unexpected entity/layer changes, and artifacts |
| 7. Engineering sign-off | **Human structural engineer** | Required before any construction or issued-for-construction use |

## Failure Handling Matrix

| Condition | Required Response |
| --- | --- |
| Unreadable PDF / unexpected Excel layout | Return `FAILED`/`PARTIAL` with file/page/sheet reference; do not guess rows |
| Corrupted DXF / recovery performed | Recover on `working/` copy only; write `repair_report.json`; preserve warnings & unsupported entities; require review |
| Ambiguous footing/column geometry | Return `NEEDS_INPUT` with candidate handles/scores/dims; wait for user selection |
| Conflicting document/drawing values | Return `CONFLICT` with both source refs and original units; wait for user decision |
| Missing required input | Return `NEEDS_INPUT`; never fill defaults |
| Invalid JSON from agent | Reject via Python validator; max 2 retries; then `FAILED` |
| Python tool crash | Record full traceback in `logs/execution.log`; return short `FAILED` summary + log path |
| Source hash mismatch | Abort immediately with `BLOCKED`; log `CRITICAL`; preserve all evidence |
| Verification failure | Return `FAILED`; never patch generated output inside `verification` |
