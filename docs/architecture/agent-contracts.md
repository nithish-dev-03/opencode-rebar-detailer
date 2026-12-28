# Agent Communication & Artifact Contracts

**Status:** Phase 3 contract specification. Python validators implementing these schemas are deferred to Phase 4.

## Shared Envelope (All Specialist Responses)

```json
{
  "schema_version": "1.0",
  "job_id": "20261228-140000-F1-a1b2c3",
  "agent": "document | cad | verification",
  "stage": "document_extraction | cad_inspection | cad_generation | verification",
  "status": "COMPLETED | PARTIAL | NEEDS_INPUT | CONFLICT | FAILED | BLOCKED",
  "artifact_path": ".tmp/jobs/<job_id>/artifacts/document_result.json",
  "summary": "Short human-readable summary under 200 characters.",
  "issues": [
    {
      "code": "MISSING_COVER",
      "severity": "blocking | warning | info",
      "message": "Clear cover not found in supplied PDF or Excel.",
      "ref": "schedule.pdf:p2"
    }
  ],
  "requires_human_review": true
}
```

### Allowed Status Values

| Status | Meaning |
| --- | --- |
| `COMPLETED` | Stage finished cleanly and artifact passed validation |
| `PARTIAL` | Artifact produced, but some items are unsupported, unverifiable, or recovered with caveats |
| `NEEDS_INPUT` | Missing required value or ambiguous geometry; user input required |
| `CONFLICT` | Contradictory values across sources; user decision required |
| `FAILED` | Tool error, unreadable input, or invalid output after bounded retries |
| `BLOCKED` | Safety gate refused execution (missing/invalid approval, hash mismatch, unapproved rules) |

### Provenance & Unit Rules

- **Provenance values:** `EXTRACTED`, `INFERRED`, `UNVERIFIED`, `APPROVED`, `MISSING`, `CONFLICTING`.
- **Units:** Preserve actual **source units** on every numeric field (do **not** assume millimetres). Any conversion must record original value, original unit, converted value, target unit, and conversion factor.
- **No LLM number copying:** Downstream generators read validated JSON artifacts directly from disk; envelopes carry paths and short summaries only.
- **Path containment:** `artifact_path` must stay inside the job directory (no `..` traversal).

## Core Artifact Schemas

### 1. `artifacts/job_manifest.json`
Tracks `schema_version`, `job_id`, `created_at`, `requested_member`, `prompt`, `mode` (`manual_brief` | `template_build`), `sources[]` (`role`, `original_path`, `preserved_copy`, `sha256`, `bytes`), `tool_versions`, `stage_states{}`, `approvals[]`, and `job_status`.

### 2. `artifacts/document_result.json`
Tracks `documents[]` (`file`, `sha256`, `type`: `pdf` | `excel`, `parser`, `warnings`), `extracted_members[]` (each numeric field carrying `value`, `unit`, `provenance`, `source_ref` such as `pdf:p2:line14` or `xlsx:Schedule!C5`, plus optional conversion metadata), `bbs_rows[]`, `missing_fields[]`, `conflicts[]`, and `unparsed_notes[]`.

### 3. `artifacts/cad_inspection.json`
Tracks `source_sha256`, `dxf_version`, `source_units` (including `$INSUNITS`), `repair_status` (`VALID` | `RECOVERABLE` | `REPAIRED` | `PARTIALLY_RECOVERED` | `INVALID` | `RECOVERY_FAILED`), `repair_report_path`, `layers_summary`, `block_count`, `modelspace_counts_by_type`, `paperspace_layouts`, `unsupported_entities[]`, `recovery_warnings[]`, `geometry_match` (`status`, `selected_handle`, `confidence`, `rotation_degrees`, `detected_dimensions` with units, `dimension_validation`, `candidates[]`, `rejected_candidates[]`), `column_match`, and `level_info`.

### 4. `artifacts/generation_input.json`
Frozen, approved snapshot fed to the Python CAD generator. Requires a structured **approval record** (a boolean flag alone is **insufficient**):

```json
{
  "approval": {
    "job_id": "20261228-140000-F1-a1b2c3",
    "approved_by": "user",
    "approval_timestamp": "2026-12-28T14:05:00+05:30",
    "approval_scope": "generate_separate_output_only",
    "source_hashes": {
      "input/source.dwg": "<sha256>",
      "input/documents/schedule.pdf": "<sha256>"
    },
    "generation_input_hash": "<sha256-of-payload-without-approval>"
  }
}
```

Also includes `resolved_geometry`, `resolved_cover`, `resolved_bars[]` (with provenance, units, and explicit supplied/approved rule references), `resolved_column`, `resolved_level`, `layer_config_path`, `resolved_conflicts[]`, and `warnings_acknowledged[]`.

### 5. `reports/verification_report.json`
Tracks `cad_integrity_status` (`PASSED` | `PASSED_WITH_WARNINGS` | `FAILED`), `engineering_approval_status` (`NOT_CERTIFIED_REQUIRES_ENGINEER_REVIEW`), `source_sha256_before`, `source_sha256_after`, `source_preserved`, `output_path`, `output_sha256`, `output_readable`, `audit_errors`, `modelspace_diff`:
- `expected_added_handles[]` (entities intentionally generated for the requested task)
- `unexpected_added_handles[]`
- `expected_removed_or_replaced_handles[]` (e.g., replaced template block definition entities when explicitly scoped)
- `unexpected_removed_handles[]`
- `template_block_present`, `template_entity_count`, `layers_verified[]`, `layer_warnings[]`, `unsupported_or_skipped_entities[]`, `artifacts_checked[]`, `missing_artifacts[]`, `warnings[]`, `errors[]`, and `requires_engineer_review: true`.

> Added or removed entity handles are **not** automatically failures; verification distinguishes expected scoped changes from unexpected mutations and always verifies source file preservation independently.
