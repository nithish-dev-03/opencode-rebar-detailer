#!/usr/bin/env python3
"""Standardized artifact contracts and strict validators (Phase 4 — Stage 2.1).

Single Python source of truth for:
- Common artifact envelope (versioned, strict types, timezone-aware ISO-8601).
- Centralized enumerations matching ``docs/architecture/agent-contracts.md``.
- Source provenance references (PDF page, Excel sheet/cell, DXF handle, SHA-256).
- Reusable issue structure.
- Artifact-specific payload validators for:
  * ``document_extraction``
  * ``cad_inspection``
  * ``repair_report``
  * ``verification_report``

Kept consistent with ``schemas/common/*.schema.json`` and
``schemas/artifacts/*.schema.json``. Uses Python standard library only (no
external validator dependency). No silent type coercion is performed.

NOTE: Stage 2.1 provides contract definitions and validators only. Full
orchestration/agent pipeline integration is deferred to later stages.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCHEMA_VERSION = "1.0"
SUPPORTED_SCHEMA_VERSIONS = frozenset({SCHEMA_VERSION})

AGENT_NAMES = frozenset({"orchestrator", "document", "cad", "verification"})
ARTIFACT_TYPES = frozenset({
    "document_extraction",
    "cad_inspection",
    "repair_report",
    "verification_report",
})
ARTIFACT_STATUSES = frozenset({
    "COMPLETED",
    "PARTIAL",
    "NEEDS_INPUT",
    "CONFLICT",
    "FAILED",
    "BLOCKED",
})
ISSUE_SEVERITIES = frozenset({"INFO", "WARNING", "ERROR", "CRITICAL"})
PROVENANCE_LABELS = frozenset({
    "EXTRACTED",
    "INFERRED",
    "UNVERIFIED",
    "APPROVED",
    "MISSING",
    "CONFLICTING",
})
CAD_INTEGRITY_STATUSES = frozenset({"PASSED", "PASSED_WITH_WARNINGS", "FAILED"})
ENGINEERING_APPROVAL_REQUIRED = "NOT_CERTIFIED_REQUIRES_ENGINEER_REVIEW"
DRAWING_FORMATS = frozenset({"dxf", "dwg"})

REQUIRED_ENVELOPE_KEYS = (
    "schema_version",
    "artifact_type",
    "artifact_id",
    "job_id",
    "agent",
    "stage",
    "status",
    "created_at",
    "summary",
    "source_references",
    "issues",
    "requires_human_review",
    "data",
)

SOURCE_REF_ALLOWED_KEYS = frozenset({
    "source_id",
    "document_path",
    "document_sha256",
    "page_number",
    "sheet_name",
    "cell_reference",
    "entity_handle",
    "location_description",
    "extraction_method",
    "quoted_text",
    "notes",
})

ISSUE_ALLOWED_KEYS = frozenset({
    "issue_id",
    "code",
    "severity",
    "message",
    "field_name",
    "source_references",
    "resolution_required",
})

MAX_QUOTED_TEXT_LEN = 1000
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ISSUE_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
EXCEL_CELL_RE = re.compile(r"^[A-Za-z]+[1-9][0-9]*(:[A-Za-z]+[1-9][0-9]*)?$")
DXF_HANDLE_RE = re.compile(r"^[0-9A-Fa-f]+$")


class ArtifactValidationError(ValueError):
    """Raised when an artifact violates its contract schema."""

    def __init__(self, message: str, errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.errors = list(errors or [message])


class UnsupportedSchemaVersionError(ArtifactValidationError):
    """Raised when an artifact declares an unsupported ``schema_version``."""


# --------------------------------------------------------------------------
# Strict primitive helpers (no silent coercion)
# --------------------------------------------------------------------------
def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _require_nonempty_str(obj: dict[str, Any], key: str, path: str, errors: list[str]) -> str | None:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        errors.append(f"{path}.{key}: must be a non-empty string.")
        return None
    return val


def _validate_optional_str(obj: dict[str, Any], key: str, path: str, errors: list[str], nonempty: bool = False) -> None:
    if key not in obj or obj[key] is None:
        return
    val = obj[key]
    if not isinstance(val, str) or (nonempty and not val.strip()):
        kind = "non-empty string" if nonempty else "string"
        errors.append(f"{path}.{key}: must be a {kind} or null.")


def _validate_sha256(value: Any, label: str, errors: list[str], allow_none: bool = False) -> None:
    if value is None and allow_none:
        return
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        errors.append(f"{label}: must be a 64-character lowercase hex SHA-256 digest.")


def _validate_iso_tz_timestamp(value: Any, label: str, errors: list[str]) -> None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{label}: must be a timezone-aware ISO-8601 timestamp string.")
        return
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        errors.append(f"{label}: invalid ISO-8601 timestamp {value!r}.")
        return
    if dt.tzinfo is None or dt.utcoffset() is None:
        errors.append(f"{label}: timestamp must be timezone-aware ({value!r}).")


def _validate_safe_rel_path(value: Any, label: str, errors: list[str]) -> None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{label}: must be a non-empty relative path string.")
        return
    if "\x00" in value:
        errors.append(f"{label}: path contains null byte.")
        return
    p = Path(value)
    if p.is_absolute() or ".." in p.parts:
        errors.append(f"{label}: must be a safe relative path without '..' traversal ({value!r}).")


def is_approved_provenance(provenance: str) -> bool:
    """Explicit helper: only ``APPROVED`` counts as approved (never ``INFERRED``)."""
    return provenance == "APPROVED"


# --------------------------------------------------------------------------
# Common sub-contracts
# --------------------------------------------------------------------------
def validate_source_reference(ref: Any, path: str = "source_reference", errors: list[str] | None = None) -> list[str]:
    local_errors: list[str] = [] if errors is None else errors
    if not isinstance(ref, dict):
        local_errors.append(f"{path}: must be a JSON object.")
        if errors is None:
            raise ArtifactValidationError(local_errors[0], local_errors)
        return local_errors

    extra = set(ref.keys()) - SOURCE_REF_ALLOWED_KEYS
    if extra:
        local_errors.append(f"{path}: unexpected field(s) {sorted(extra)}.")

    _require_nonempty_str(ref, "source_id", path, local_errors)
    doc_path = ref.get("document_path")
    _validate_safe_rel_path(doc_path, f"{path}.document_path", local_errors)
    if "document_sha256" in ref:
        _validate_sha256(ref["document_sha256"], f"{path}.document_sha256", local_errors, allow_none=True)

    if "page_number" in ref and ref["page_number"] is not None:
        pg = ref["page_number"]
        if not _is_int(pg) or pg < 1:
            local_errors.append(f"{path}.page_number: must be a positive integer (>= 1) or null.")

    _validate_optional_str(ref, "sheet_name", path, local_errors, nonempty=True)

    if "cell_reference" in ref and ref["cell_reference"] is not None:
        cell = ref["cell_reference"]
        if not isinstance(cell, str) or not EXCEL_CELL_RE.fullmatch(cell):
            local_errors.append(
                f"{path}.cell_reference: must be a valid Excel A1 reference or range (e.g. 'C5', 'A1:D10') or null."
            )

    if "entity_handle" in ref and ref["entity_handle"] is not None:
        handle = ref["entity_handle"]
        if not isinstance(handle, str) or not DXF_HANDLE_RE.fullmatch(handle):
            local_errors.append(f"{path}.entity_handle: must be a hex DXF handle string or null.")

    _validate_optional_str(ref, "location_description", path, local_errors)
    _validate_optional_str(ref, "extraction_method", path, local_errors)
    _validate_optional_str(ref, "notes", path, local_errors)

    if "quoted_text" in ref and ref["quoted_text"] is not None:
        qt = ref["quoted_text"]
        if not isinstance(qt, str):
            local_errors.append(f"{path}.quoted_text: must be a string or null.")
        elif len(qt) > MAX_QUOTED_TEXT_LEN:
            local_errors.append(
                f"{path}.quoted_text: exceeds maximum compact excerpt length ({MAX_QUOTED_TEXT_LEN} chars)."
            )

    if errors is None and local_errors:
        raise ArtifactValidationError(local_errors[0], local_errors)
    return local_errors


def validate_issue(issue: Any, path: str = "issue", errors: list[str] | None = None) -> list[str]:
    local_errors: list[str] = [] if errors is None else errors
    if not isinstance(issue, dict):
        local_errors.append(f"{path}: must be a JSON object.")
        if errors is None:
            raise ArtifactValidationError(local_errors[0], local_errors)
        return local_errors

    extra = set(issue.keys()) - ISSUE_ALLOWED_KEYS
    if extra:
        local_errors.append(f"{path}: unexpected field(s) {sorted(extra)}.")

    _require_nonempty_str(issue, "issue_id", path, local_errors)
    code = issue.get("code")
    if not isinstance(code, str) or not ISSUE_CODE_RE.fullmatch(code):
        local_errors.append(f"{path}.code: must match uppercase identifier pattern {ISSUE_CODE_RE.pattern}.")
    sev = issue.get("severity")
    if sev not in ISSUE_SEVERITIES:
        local_errors.append(f"{path}.severity: invalid severity {sev!r}; allowed {sorted(ISSUE_SEVERITIES)}.")
    _require_nonempty_str(issue, "message", path, local_errors)
    _validate_optional_str(issue, "field_name", path, local_errors)
    if not isinstance(issue.get("resolution_required"), bool):
        local_errors.append(f"{path}.resolution_required: must be a boolean.")
    if "source_references" in issue:
        srefs = issue["source_references"]
        if not isinstance(srefs, list):
            local_errors.append(f"{path}.source_references: must be a list.")
        else:
            for i, sr in enumerate(srefs):
                validate_source_reference(sr, f"{path}.source_references[{i}]", local_errors)

    if errors is None and local_errors:
        raise ArtifactValidationError(local_errors[0], local_errors)
    return local_errors


def _validate_source_ref_list(value: Any, label: str, errors: list[str], min_items: int = 0) -> None:
    if not isinstance(value, list):
        errors.append(f"{label}: must be a list.")
        return
    if len(value) < min_items:
        errors.append(f"{label}: must contain at least {min_items} source reference(s).")
    for i, sr in enumerate(value):
        validate_source_reference(sr, f"{label}[{i}]", errors)


# --------------------------------------------------------------------------
# Artifact-specific data validators
# --------------------------------------------------------------------------
def validate_extracted_value(item: Any, path: str, errors: list[str]) -> None:
    if not isinstance(item, dict):
        errors.append(f"{path}: must be a JSON object.")
        return
    _require_nonempty_str(item, "field_name", path, errors)
    if "value" not in item:
        errors.append(f"{path}.value: required key missing.")
    prov = item.get("provenance")
    if prov not in PROVENANCE_LABELS:
        errors.append(f"{path}.provenance: invalid provenance {prov!r}; allowed {sorted(PROVENANCE_LABELS)}.")
    elif prov == "MISSING" and item.get("value") is not None:
        errors.append(f"{path}: MISSING provenance must not carry a fabricated value (must be null).")
    _validate_optional_str(item, "unit", path, errors)
    _validate_optional_str(item, "notes", path, errors)
    if "confidence" in item and item["confidence"] is not None:
        conf = item["confidence"]
        if not _is_number(conf) or not (0.0 <= float(conf) <= 1.0):
            errors.append(f"{path}.confidence: must be a number between 0.0 and 1.0, or null.")
    if "source_reference" in item and item["source_reference"] is not None:
        validate_source_reference(item["source_reference"], f"{path}.source_reference", errors)


def validate_document_extraction_data(data: Any, errors: list[str]) -> None:
    if not isinstance(data, dict):
        errors.append("data: must be a JSON object.")
        return
    for key in (
        "documents_processed",
        "extracted_values",
        "missing_values",
        "conflicting_values",
        "source_references",
        "extraction_summary",
    ):
        if key not in data:
            errors.append(f"data.{key}: missing required field.")
    if "documents_processed" in data:
        if not isinstance(data["documents_processed"], list) or not all(
            isinstance(d, dict) for d in data["documents_processed"]
        ):
            errors.append("data.documents_processed: must be a list of objects.")
    if "extracted_values" in data:
        if not isinstance(data["extracted_values"], list):
            errors.append("data.extracted_values: must be a list.")
        else:
            for i, ev in enumerate(data["extracted_values"]):
                validate_extracted_value(ev, f"data.extracted_values[{i}]", errors)
    if "missing_values" in data and not isinstance(data["missing_values"], list):
        errors.append("data.missing_values: must be a list.")
    if "conflicting_values" in data:
        if not isinstance(data["conflicting_values"], list):
            errors.append("data.conflicting_values: must be a list.")
        else:
            for i, cf in enumerate(data["conflicting_values"]):
                p = f"data.conflicting_values[{i}]"
                if not isinstance(cf, dict):
                    errors.append(f"{p}: must be a JSON object.")
                    continue
                _require_nonempty_str(cf, "field_name", p, errors)
                _validate_source_ref_list(cf.get("source_references"), f"{p}.source_references", errors, min_items=2)
    if "source_references" in data:
        _validate_source_ref_list(data["source_references"], "data.source_references", errors)
    if "extraction_summary" in data and not isinstance(data["extraction_summary"], str):
        errors.append("data.extraction_summary: must be a string.")


def validate_cad_inspection_data(data: Any, errors: list[str]) -> None:
    if not isinstance(data, dict):
        errors.append("data: must be a JSON object.")
        return
    for key in (
        "source_drawing",
        "file_format",
        "dxf_version",
        "units",
        "layers",
        "layouts",
        "blocks",
        "entity_summary",
        "unsupported_entities",
        "inspection_warnings",
    ):
        if key not in data:
            errors.append(f"data.{key}: missing required field.")
    if "source_drawing" in data:
        _require_nonempty_str(data, "source_drawing", "data", errors)
    if "file_format" in data and data["file_format"] not in DRAWING_FORMATS:
        errors.append(f"data.file_format: must be one of {sorted(DRAWING_FORMATS)}.")
    _validate_optional_str(data, "dxf_version", "data", errors)
    if "units" in data and data["units"] is not None and not isinstance(data["units"], (dict, str)):
        errors.append("data.units: must be an object, string, or null.")
    for lk in ("layers", "layouts", "blocks", "unsupported_entities"):
        if lk in data and not isinstance(data[lk], list):
            errors.append(f"data.{lk}: must be a list.")
    if "entity_summary" in data and not isinstance(data["entity_summary"], dict):
        errors.append("data.entity_summary: must be a JSON object.")
    if "inspection_warnings" in data:
        iw = data["inspection_warnings"]
        if not isinstance(iw, list) or not all(isinstance(x, str) for x in iw):
            errors.append("data.inspection_warnings: must be a list of strings.")


def validate_repair_report_data(data: Any, errors: list[str]) -> None:
    if not isinstance(data, dict):
        errors.append("data: must be a JSON object.")
        return
    for key in (
        "source_file",
        "output_file",
        "original_sha256",
        "output_sha256",
        "repair_actions",
        "unsupported_entities",
        "skipped_entities",
        "warnings",
        "source_preserved",
    ):
        if key not in data:
            errors.append(f"data.{key}: missing required field.")
    if "source_file" in data:
        _require_nonempty_str(data, "source_file", "data", errors)
    _validate_optional_str(data, "output_file", "data", errors)
    if "original_sha256" in data:
        _validate_sha256(data["original_sha256"], "data.original_sha256", errors, allow_none=False)
    if "output_sha256" in data:
        _validate_sha256(data["output_sha256"], "data.output_sha256", errors, allow_none=True)
    for lk in ("repair_actions", "unsupported_entities", "skipped_entities"):
        if lk in data and not isinstance(data[lk], list):
            errors.append(f"data.{lk}: must be a list.")
    if "warnings" in data:
        w = data["warnings"]
        if not isinstance(w, list) or not all(isinstance(x, str) for x in w):
            errors.append("data.warnings: must be a list of strings.")
    if "source_preserved" in data and not isinstance(data["source_preserved"], bool):
        errors.append("data.source_preserved: must be a boolean.")


def validate_verification_report_data(data: Any, errors: list[str]) -> None:
    if not isinstance(data, dict):
        errors.append("data: must be a JSON object.")
        return
    for key in (
        "source_drawing_hash",
        "output_drawing_hash",
        "output_readable",
        "entity_checks",
        "layer_checks",
        "unsupported_entities",
        "skipped_entities",
        "source_preservation_checks",
        "verification_warnings",
        "cad_integrity_status",
        "engineering_approval_status",
    ):
        if key not in data:
            errors.append(f"data.{key}: missing required field.")
    if "source_drawing_hash" in data:
        _validate_sha256(data["source_drawing_hash"], "data.source_drawing_hash", errors, allow_none=False)
    if "output_drawing_hash" in data:
        _validate_sha256(data["output_drawing_hash"], "data.output_drawing_hash", errors, allow_none=True)
    if "output_readable" in data and not isinstance(data["output_readable"], bool):
        errors.append("data.output_readable: must be a boolean.")
    for dk in ("entity_checks", "layer_checks", "source_preservation_checks"):
        if dk in data and not isinstance(data[dk], dict):
            errors.append(f"data.{dk}: must be a JSON object.")
    for lk in ("unsupported_entities", "skipped_entities"):
        if lk in data and not isinstance(data[lk], list):
            errors.append(f"data.{lk}: must be a list.")
    if "verification_warnings" in data:
        vw = data["verification_warnings"]
        if not isinstance(vw, list) or not all(isinstance(x, str) for x in vw):
            errors.append("data.verification_warnings: must be a list of strings.")
    if "cad_integrity_status" in data and data["cad_integrity_status"] not in CAD_INTEGRITY_STATUSES:
        errors.append(
            f"data.cad_integrity_status: must be one of {sorted(CAD_INTEGRITY_STATUSES)}."
        )
    if "engineering_approval_status" in data and data["engineering_approval_status"] != ENGINEERING_APPROVAL_REQUIRED:
        errors.append(
            f"data.engineering_approval_status: must remain {ENGINEERING_APPROVAL_REQUIRED!r} "
            "(CAD verification never certifies engineering adequacy)."
        )


DATA_VALIDATORS: dict[str, Callable[[Any, list[str]], None]] = {
    "document_extraction": validate_document_extraction_data,
    "cad_inspection": validate_cad_inspection_data,
    "repair_report": validate_repair_report_data,
    "verification_report": validate_verification_report_data,
}


# --------------------------------------------------------------------------
# Common envelope validator & builder
# --------------------------------------------------------------------------
def validate_artifact_envelope(
    artifact: Any,
    expected_job_id: str | None = None,
    expected_artifact_type: str | None = None,
) -> dict[str, Any]:
    """Strictly validate an artifact envelope and its type-specific ``data`` payload."""
    if not isinstance(artifact, dict):
        raise ArtifactValidationError("Artifact must be a JSON object.")

    version = artifact.get("schema_version")
    if not isinstance(version, str) or version not in SUPPORTED_SCHEMA_VERSIONS:
        raise UnsupportedSchemaVersionError(
            f"Unsupported artifact schema_version {version!r}; supported: {sorted(SUPPORTED_SCHEMA_VERSIONS)}."
        )

    errors: list[str] = []
    for key in REQUIRED_ENVELOPE_KEYS:
        if key not in artifact:
            errors.append(f"artifact.{key}: missing required envelope field.")

    atype = artifact.get("artifact_type")
    if atype not in ARTIFACT_TYPES:
        errors.append(f"artifact.artifact_type: invalid type {atype!r}; allowed {sorted(ARTIFACT_TYPES)}.")
    elif expected_artifact_type is not None and atype != expected_artifact_type:
        errors.append(
            f"artifact.artifact_type: expected {expected_artifact_type!r}, got {atype!r}."
        )

    _require_nonempty_str(artifact, "artifact_id", "artifact", errors)
    jid = _require_nonempty_str(artifact, "job_id", "artifact", errors)
    if expected_job_id is not None and jid != expected_job_id:
        errors.append(f"artifact.job_id: expected {expected_job_id!r}, got {jid!r}.")

    agent = artifact.get("agent")
    if agent not in AGENT_NAMES:
        errors.append(f"artifact.agent: invalid agent {agent!r}; allowed {sorted(AGENT_NAMES)}.")

    _require_nonempty_str(artifact, "stage", "artifact", errors)

    status = artifact.get("status")
    if status not in ARTIFACT_STATUSES:
        errors.append(f"artifact.status: invalid status {status!r}; allowed {sorted(ARTIFACT_STATUSES)}.")

    _validate_iso_tz_timestamp(artifact.get("created_at"), "artifact.created_at", errors)
    _require_nonempty_str(artifact, "summary", "artifact", errors)

    if "source_references" in artifact:
        _validate_source_ref_list(artifact["source_references"], "artifact.source_references", errors)

    issues_list = artifact.get("issues")
    if not isinstance(issues_list, list):
        errors.append("artifact.issues: must be a list.")
        issues_list = []
    else:
        for i, iss in enumerate(issues_list):
            validate_issue(iss, f"artifact.issues[{i}]", errors)

    rhr = artifact.get("requires_human_review")
    if not isinstance(rhr, bool):
        errors.append("artifact.requires_human_review: must be a boolean.")
    elif status in {"NEEDS_INPUT", "CONFLICT", "BLOCKED"} and rhr is False:
        errors.append(
            f"artifact.requires_human_review: must be true when status is {status!r}."
        )

    if status == "COMPLETED":
        for i, iss in enumerate(issues_list):
            if (
                isinstance(iss, dict)
                and iss.get("severity") == "CRITICAL"
                and iss.get("resolution_required") is True
            ):
                errors.append(
                    f"artifact.status: cannot be 'COMPLETED' while unresolved CRITICAL issue exists at issues[{i}]."
                )

    if atype in DATA_VALIDATORS and "data" in artifact:
        DATA_VALIDATORS[atype](artifact["data"], errors)

    if errors:
        raise ArtifactValidationError(
            f"Artifact validation failed with {len(errors)} error(s): {errors[0]}",
            errors=errors,
        )
    return artifact


def build_artifact_envelope(
    *,
    artifact_type: str,
    artifact_id: str,
    job_id: str,
    agent: str,
    stage: str,
    status: str,
    summary: str,
    data: dict[str, Any],
    source_references: list[dict[str, Any]] | None = None,
    issues: list[dict[str, Any]] | None = None,
    requires_human_review: bool = True,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Construct and validate a standard v1.0 artifact envelope."""
    artifact = {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": artifact_type,
        "artifact_id": artifact_id,
        "job_id": job_id,
        "agent": agent,
        "stage": stage,
        "status": status,
        "created_at": created_at or datetime.now(timezone.utc).isoformat(),
        "summary": summary,
        "source_references": list(source_references or []),
        "issues": list(issues or []),
        "requires_human_review": requires_human_review,
        "data": data,
    }
    return validate_artifact_envelope(artifact, expected_job_id=job_id, expected_artifact_type=artifact_type)
