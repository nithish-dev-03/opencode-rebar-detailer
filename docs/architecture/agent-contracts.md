# Agent Communication & Artifact Contracts

**Status:** Phase 4 — Stage 2.1 implemented (standalone contract schemas, validators, and safe JSON reader/writer CLI). Agent and pipeline integration is pending later Phase 4 stages.

## Implementation Sources

| Component | Path |
| --- | --- |
| Python validator & constants | `.opencode/tools/artifact_contracts.py` |
| Safe JSON reader/writer & CLI | `.opencode/tools/artifact_io.py` |
| Common JSON Schemas (Draft 2020-12) | `schemas/common/artifact-envelope.schema.json`, `schemas/common/source-reference.schema.json`, `schemas/common/issue.schema.json` |
| Artifact JSON Schemas (Draft 2020-12) | `schemas/artifacts/document-extraction.schema.json`, `schemas/artifacts/cad-inspection.schema.json`, `schemas/artifacts/repair-report.schema.json`, `schemas/artifacts/verification-report.schema.json` |
| Automated tests | `tests/test_artifact_contracts.py`, `tests/test_artifact_io.py` |

> **Stdlib-only validation:** `artifact_contracts.py` validates strictly with Python's standard library (no silent type coercion, no `jsonschema` or `pydantic` dependency required).

## Shared Artifact Envelope (v1.0)

Every persisted agent artifact conforms to this common envelope (`schema_version: "1.0"`):

```json
{
  "schema_version": "1.0",
  "artifact_type": "document_extraction | cad_inspection | repair_report | verification_report",
  "artifact_id": "art_001",
  "job_id": "20261228-140000-F1-a1b2c3",
  "agent": "orchestrator | document | cad | verification",
  "stage": "document_extraction",
  "status": "COMPLETED | PARTIAL | NEEDS_INPUT | CONFLICT | FAILED | BLOCKED",
  "created_at": "2026-12-28T10:00:00+00:00",
  "summary": "Short human-readable summary.",
  "source_references": [],
  "issues": [],
  "requires_human_review": true,
  "data": {}
}
```

- `created_at` must be a timezone-aware ISO-8601 timestamp string (naive timestamps are rejected).
- `schema_version` must be in `SUPPORTED_SCHEMA_VERSIONS` (`{"1.0"}`); unsupported versions raise `UnsupportedSchemaVersionError`.
- `requires_human_review` must be `true` whenever `status` is `NEEDS_INPUT`, `CONFLICT`, or `BLOCKED`.
- `status: "COMPLETED"` is rejected if any issue has `severity: "CRITICAL"` and `resolution_required: true`.

### Centralized Enumerations

**Artifact Statuses (`ARTIFACT_STATUSES`):**

| Status | Meaning |
| --- | --- |
| `COMPLETED` | Stage finished cleanly and artifact passed validation |
| `PARTIAL` | Artifact produced, but some items are unsupported, unverifiable, or recovered with caveats |
| `NEEDS_INPUT` | Missing required value or ambiguous geometry; user input required |
| `CONFLICT` | Contradictory values across sources; user decision required |
| `FAILED` | Tool error, unreadable input, or invalid output after bounded retries |
| `BLOCKED` | Safety gate refused execution (missing/invalid approval, hash mismatch, unapproved rules) |

**Issue Severities (`ISSUE_SEVERITIES`):** `INFO`, `WARNING`, `ERROR`, `CRITICAL`.

**Provenance Labels (`PROVENANCE_LABELS`):** `EXTRACTED`, `INFERRED`, `UNVERIFIED`, `APPROVED`, `MISSING`, `CONFLICTING`.
- `INFERRED` never silently becomes `APPROVED` (`is_approved_provenance()` returns `True` only for `"APPROVED"`).
- `MISSING` provenance must carry `value: null` (no fabricated defaults).
- `conflicting_values[]` items must preserve at least two `source_references`.

**CAD Integrity vs. Engineering Approval:**
- `CAD_INTEGRITY_STATUSES`: `PASSED`, `PASSED_WITH_WARNINGS`, `FAILED`.
- `verification_report.data.engineering_approval_status` must remain `"NOT_CERTIFIED_REQUIRES_ENGINEER_REVIEW"`.

### Reusable Sub-Contracts

**`source_reference` (`additionalProperties: false`):**
- Required: `source_id`, `document_path` (safe relative path, no `..`, no null byte).
- Optional/nullable: `document_sha256` (64-char lowercase hex), `page_number` (positive int >= 1), `sheet_name` (non-empty string), `cell_reference` (Excel A1 or range, e.g., `C5`, `A1:D10`), `entity_handle` (hex DXF handle), `location_description`, `extraction_method`, `quoted_text` (max 1000 chars), `notes`.

**`issue` (`additionalProperties: false`):**
- Required: `issue_id`, `code` (`^[A-Z][A-Z0-9_]*$`), `severity` (`INFO` | `WARNING` | `ERROR` | `CRITICAL`), `message`, `resolution_required` (boolean).
- Optional: `field_name` (string or null), `source_references` (array of `source_reference`).

### Units & Handoff Rules

- **Units:** Preserve actual **source units** on every numeric field (do **not** assume millimetres). Any conversion must record original value, original unit, converted value, target unit, and conversion factor.
- **No LLM number copying:** Downstream generators read validated JSON artifacts directly from disk; envelopes passed between agents carry paths and short summaries only.
- **Path containment:** Artifacts written via `artifact_io.py` are restricted to `.json` files under `artifacts/`, `reports/`, or `logs/` inside the job directory. Writes to `input/`, `output/`, `working/`, symlinks, `..` traversal, `job_manifest.json`, and `.job_manifest.lock` are rejected.

## Safe Read/Write Workflow (`artifact_io.py`)

- **Write (`write_artifact`):** Checks `job_id` against `artifacts/job_manifest.json` (when present) → validates full envelope & payload **before** touching disk → resolves target under `artifacts/`, `reports/`, or `logs/` → computes SHA-256 of encoded UTF-8 bytes → publishes atomically via `file_integrity.atomic_write_bytes()` (default `allow_existing=False`).
- **Read (`read_artifact`):** Validates regular `.json` file (optionally confined to `job_dir`) → hashes exact bytes read → parses JSON → validates envelope & schema version without modifying the file.

## Artifact Types

### 1. `document_extraction` (`schemas/artifacts/document-extraction.schema.json`)
Required `data` fields: `documents_processed[]`, `extracted_values[]` (`field_name`, `value`, `provenance`, optional `unit`, `confidence` in `[0, 1]`, `source_reference`, `notes`), `missing_values[]`, `conflicting_values[]` (`field_name`, `source_references` min 2, optional `values`), `source_references[]`, `extraction_summary`.

### 2. `cad_inspection` (`schemas/artifacts/cad-inspection.schema.json`)
Required `data` fields: `source_drawing`, `file_format` (`dxf` | `dwg`), `dxf_version`, `units`, `layers[]`, `layouts[]`, `blocks[]`, `entity_summary{}`, `unsupported_entities[]`, `inspection_warnings[]`.

### 3. `repair_report` (`schemas/artifacts/repair-report.schema.json`)
Contract only (non-destructive repair logic is deferred to later stages). Required `data` fields: `source_file`, `output_file`, `original_sha256`, `output_sha256`, `repair_actions[]`, `unsupported_entities[]`, `skipped_entities[]`, `warnings[]`, `source_preserved` (boolean).

### 4. `verification_report` (`schemas/artifacts/verification-report.schema.json`)
Required `data` fields: `source_drawing_hash`, `output_drawing_hash`, `output_readable` (boolean), `entity_checks{}`, `layer_checks{}`, `unsupported_entities[]`, `skipped_entities[]`, `source_preservation_checks{}`, `verification_warnings[]`, `cad_integrity_status` (`PASSED` | `PASSED_WITH_WARNINGS` | `FAILED`), `engineering_approval_status` (`NOT_CERTIFIED_REQUIRES_ENGINEER_REVIEW`).

> Added or removed entity handles are **not** automatically failures; verification distinguishes expected scoped changes from unexpected mutations and always verifies source file preservation independently.

## Related Pending Artifacts (Not in Stage 2.1)

- `artifacts/job_manifest.json` — implemented in Stage 1 via `.opencode/tools/job_manager.py` (separate manifest schema).
- `artifacts/generation_input.json` and structured approval records — deferred to a later Phase 4 stage.
