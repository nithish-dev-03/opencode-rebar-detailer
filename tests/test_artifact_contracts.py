"""Tests for .opencode/tools/artifact_contracts.py (unittest & pytest compatible)."""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".opencode" / "tools"))

import artifact_contracts as ac  # noqa: E402

SAMPLE_SHA_A = "a" * 64
SAMPLE_SHA_B = "b" * 64
SAMPLE_SHA_C = "c" * 64
SAMPLE_TS = "2026-12-28T10:00:00+00:00"


def _make_source_ref(**overrides):
    ref = {
        "source_id": "src_001",
        "document_path": "input/documents/schedule.pdf",
        "document_sha256": SAMPLE_SHA_A,
        "page_number": 3,
        "sheet_name": None,
        "cell_reference": None,
        "entity_handle": None,
        "location_description": "Foundation schedule table",
        "extraction_method": "text",
        "quoted_text": "F1 2000x2000x500",
        "notes": "",
    }
    ref.update(overrides)
    return ref


def _make_excel_ref(**overrides):
    base = {
        "source_id": "src_002",
        "document_path": "input/documents/bbs.xlsx",
        "document_sha256": SAMPLE_SHA_B,
        "page_number": None,
        "sheet_name": "Schedule",
        "cell_reference": "C5",
        "location_description": "Row 5 footing cover",
        "extraction_method": "openpyxl",
        "quoted_text": "50",
    }
    base.update(overrides)
    return _make_source_ref(**base)


def _make_dxf_ref(**overrides):
    return _make_source_ref(
        source_id="src_003",
        document_path="input/footing.dxf",
        document_sha256=SAMPLE_SHA_C,
        page_number=None,
        sheet_name=None,
        cell_reference=None,
        entity_handle="1A2F",
        location_description="F1 outer polyline",
        extraction_method="ezdxf",
        quoted_text=None,
        **overrides,
    )


def _make_issue(**overrides):
    issue = {
        "issue_id": "iss_001",
        "code": "MISSING_COVER",
        "severity": "WARNING",
        "message": "Clear cover not confirmed.",
        "field_name": "cover",
        "source_references": [],
        "resolution_required": True,
    }
    issue.update(overrides)
    return issue


def _make_document_extraction_data(**overrides):
    data = {
        "documents_processed": [
            {"file": "input/documents/schedule.pdf", "type": "pdf", "sha256": SAMPLE_SHA_A}
        ],
        "extracted_values": [
            {
                "field_name": "footing_width",
                "value": 2000,
                "unit": "mm",
                "provenance": "EXTRACTED",
                "confidence": 0.95,
                "source_reference": _make_source_ref(),
                "notes": None,
            }
        ],
        "missing_values": [{"field_name": "top_bars", "reason": "Not stated"}],
        "conflicting_values": [],
        "source_references": [_make_source_ref()],
        "extraction_summary": "Extracted F1 width from schedule page 3.",
    }
    data.update(overrides)
    return data


def _make_cad_inspection_data(**overrides):
    data = {
        "source_drawing": "input/footing.dxf",
        "file_format": "dxf",
        "dxf_version": "AC1032",
        "units": {"insunits": 4, "name": "mm"},
        "layers": [{"name": "0"}, {"name": "CONCRETE"}],
        "layouts": ["Model"],
        "blocks": ["REBAR_DETAIL_F1"],
        "entity_summary": {"LWPOLYLINE": 4, "TEXT": 2},
        "unsupported_entities": [],
        "inspection_warnings": [],
    }
    data.update(overrides)
    return data


def _make_repair_report_data(**overrides):
    data = {
        "source_file": "input/footing.dxf",
        "output_file": "working/repaired.dxf",
        "original_sha256": SAMPLE_SHA_C,
        "output_sha256": SAMPLE_SHA_A,
        "repair_actions": ["recovered_header"],
        "unsupported_entities": [],
        "skipped_entities": [],
        "warnings": ["Synthetic report only"],
        "source_preserved": True,
    }
    data.update(overrides)
    return data


def _make_verification_report_data(**overrides):
    data = {
        "source_drawing_hash": SAMPLE_SHA_C,
        "output_drawing_hash": SAMPLE_SHA_B,
        "output_readable": True,
        "entity_checks": {"audit_errors": 0},
        "layer_checks": {"layers_verified": ["CONCRETE"]},
        "unsupported_entities": [],
        "skipped_entities": [],
        "source_preservation_checks": {"source_preserved": True},
        "verification_warnings": [],
        "cad_integrity_status": "PASSED",
        "engineering_approval_status": ac.ENGINEERING_APPROVAL_REQUIRED,
    }
    data.update(overrides)
    return data


def _make_envelope(artifact_type="document_extraction", data=None, **overrides):
    if data is None:
        data = _make_document_extraction_data()
    env = {
        "schema_version": ac.SCHEMA_VERSION,
        "artifact_type": artifact_type,
        "artifact_id": "artifact_001",
        "job_id": "job_001",
        "agent": "document",
        "stage": artifact_type,
        "status": "COMPLETED",
        "created_at": SAMPLE_TS,
        "summary": "Synthetic valid artifact.",
        "source_references": [],
        "issues": [],
        "requires_human_review": False,
        "data": data,
    }
    env.update(overrides)
    return env


class TestArtifactContracts(unittest.TestCase):
    # Item 1: Valid common artifact envelope
    def test_valid_common_envelope_and_builder(self):
        env = ac.build_artifact_envelope(
            artifact_type="document_extraction",
            artifact_id="art_001",
            job_id="job_123",
            agent="document",
            stage="document_extraction",
            status="COMPLETED",
            summary="Processed schedule.",
            data=_make_document_extraction_data(),
            source_references=[_make_source_ref(), _make_excel_ref(), _make_dxf_ref()],
            issues=[_make_issue()],
            requires_human_review=True,
            created_at="2026-12-28T15:30:00+05:30",
        )
        self.assertEqual(env["schema_version"], "1.0")
        self.assertEqual(env["job_id"], "job_123")
        self.assertIs(ac.validate_artifact_envelope(env, expected_job_id="job_123"), env)

    # Item 2: Missing required envelope fields
    def test_missing_required_envelope_fields(self):
        for field in ac.REQUIRED_ENVELOPE_KEYS:
            if field == "schema_version":
                continue  # tested separately as unsupported version
            env = _make_envelope()
            del env[field]
            with self.subTest(missing=field):
                with self.assertRaises(ac.ArtifactValidationError) as ctx:
                    ac.validate_artifact_envelope(env)
                self.assertTrue(any(field in e for e in ctx.exception.errors))

    def test_non_object_artifact_rejected(self):
        for bad in (None, [], "string", 123):
            with self.subTest(bad=bad):
                with self.assertRaises(ac.ArtifactValidationError):
                    ac.validate_artifact_envelope(bad)

    # Item 3: Unsupported schema_version
    def test_unsupported_schema_version(self):
        for bad_ver in ("2.0", "0.9", None, 1.0, ""):
            env = _make_envelope(schema_version=bad_ver)
            with self.subTest(schema_version=bad_ver):
                with self.assertRaises(ac.UnsupportedSchemaVersionError):
                    ac.validate_artifact_envelope(env)

    # Item 4: Invalid / naive timestamps
    def test_invalid_timestamps(self):
        for bad_ts in (
            "2026-12-28T10:00:00",  # naive (no tz)
            "2026-12-28",           # date only, naive
            "not-a-timestamp",
            "",
            None,
            1700000000,
        ):
            env = _make_envelope(created_at=bad_ts)
            with self.subTest(created_at=bad_ts):
                with self.assertRaises(ac.ArtifactValidationError):
                    ac.validate_artifact_envelope(env)

    def test_valid_utc_z_timestamp_accepted(self):
        env = _make_envelope(created_at="2026-12-28T10:00:00Z")
        ac.validate_artifact_envelope(env)

    # Item 5: Invalid artifact status
    def test_invalid_artifact_status(self):
        for bad_status in ("DONE", "OK", "completed", "PENDING", None, 1):
            env = _make_envelope(status=bad_status)
            with self.subTest(status=bad_status):
                with self.assertRaises(ac.ArtifactValidationError):
                    ac.validate_artifact_envelope(env)

    # Item 6: Invalid agent name
    def test_invalid_agent_name(self):
        for bad_agent in ("planner", "llm", "DOCUMENT", "", None):
            env = _make_envelope(agent=bad_agent)
            with self.subTest(agent=bad_agent):
                with self.assertRaises(ac.ArtifactValidationError):
                    ac.validate_artifact_envelope(env)

    # Items 7-10: Valid artifacts for all 4 types
    def test_valid_document_extraction_artifact(self):
        env = _make_envelope("document_extraction", _make_document_extraction_data(), agent="document")
        ac.validate_artifact_envelope(env, expected_artifact_type="document_extraction")

    def test_valid_cad_inspection_artifact(self):
        env = _make_envelope("cad_inspection", _make_cad_inspection_data(), agent="cad")
        ac.validate_artifact_envelope(env, expected_artifact_type="cad_inspection")

    def test_valid_repair_report_artifact(self):
        env = _make_envelope("repair_report", _make_repair_report_data(), agent="cad")
        ac.validate_artifact_envelope(env, expected_artifact_type="repair_report")

    def test_valid_verification_report_artifact(self):
        env = _make_envelope(
            "verification_report",
            _make_verification_report_data(),
            agent="verification",
            requires_human_review=True,
        )
        ac.validate_artifact_envelope(env, expected_artifact_type="verification_report")

    # Item 11: Invalid artifact-specific data & cross-field rules
    def test_invalid_artifact_specific_data(self):
        # document_extraction missing required field
        bad_doc = _make_document_extraction_data()
        del bad_doc["extraction_summary"]
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(_make_envelope("document_extraction", bad_doc))

        # cad_inspection invalid file_format
        bad_cad = _make_cad_inspection_data(file_format="pdf")
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(_make_envelope("cad_inspection", bad_cad, agent="cad"))

        # repair_report non-bool source_preserved and bad sha256
        bad_rep = _make_repair_report_data(source_preserved="yes", original_sha256="NOT_HEX")
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(_make_envelope("repair_report", bad_rep, agent="cad"))

        # verification_report claiming engineering certification
        bad_ver = _make_verification_report_data(engineering_approval_status="CERTIFIED")
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(
                _make_envelope("verification_report", bad_ver, agent="verification")
            )

        # verification_report invalid cad_integrity_status
        bad_ver2 = _make_verification_report_data(cad_integrity_status="OK")
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(
                _make_envelope("verification_report", bad_ver2, agent="verification")
            )

        # Non-object data
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(_make_envelope("cad_inspection", [], agent="cad"))

        # Expected job_id & artifact_type mismatches
        env = _make_envelope()
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(env, expected_job_id="other_job")
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(env, expected_artifact_type="cad_inspection")

        # Unknown artifact_type
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(_make_envelope(artifact_type="unknown_type"))

    def test_missing_provenance_cannot_carry_fabricated_value(self):
        bad_data = _make_document_extraction_data(
            extracted_values=[
                {
                    "field_name": "cover",
                    "value": 50,
                    "unit": "mm",
                    "provenance": "MISSING",
                }
            ]
        )
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(_make_envelope("document_extraction", bad_data))

        ok_data = _make_document_extraction_data(
            extracted_values=[
                {
                    "field_name": "cover",
                    "value": None,
                    "unit": None,
                    "provenance": "MISSING",
                }
            ]
        )
        ac.validate_artifact_envelope(_make_envelope("document_extraction", ok_data))

    def test_confidence_rejects_booleans_and_out_of_range(self):
        for bad_conf in (True, False, -0.1, 1.01, "0.8"):
            data = _make_document_extraction_data(
                extracted_values=[
                    {
                        "field_name": "width",
                        "value": 2000,
                        "provenance": "EXTRACTED",
                        "confidence": bad_conf,
                    }
                ]
            )
            with self.subTest(confidence=bad_conf):
                with self.assertRaises(ac.ArtifactValidationError):
                    ac.validate_artifact_envelope(_make_envelope("document_extraction", data))

    def test_requires_human_review_and_critical_issue_rules(self):
        for st in ("NEEDS_INPUT", "CONFLICT", "BLOCKED"):
            with self.subTest(status=st):
                with self.assertRaises(ac.ArtifactValidationError):
                    ac.validate_artifact_envelope(_make_envelope(status=st, requires_human_review=False))
                ac.validate_artifact_envelope(_make_envelope(status=st, requires_human_review=True))

        # COMPLETED rejected with unresolved CRITICAL issue
        crit_issue = _make_issue(severity="CRITICAL", resolution_required=True)
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(
                _make_envelope(status="COMPLETED", issues=[crit_issue], requires_human_review=True)
            )
        # COMPLETED allowed if CRITICAL issue is already resolved (resolution_required=False)
        resolved_crit = _make_issue(severity="CRITICAL", resolution_required=False)
        ac.validate_artifact_envelope(
            _make_envelope(status="COMPLETED", issues=[resolved_crit], requires_human_review=True)
        )

    # Item 12: Invalid source_reference structure
    def test_invalid_source_reference_structures(self):
        cases = [
            "not-a-dict",
            _make_source_ref(extra_key="nope"),
            _make_source_ref(source_id=""),
            _make_source_ref(document_path="/abs/path.pdf"),
            _make_source_ref(document_path="../escape.pdf"),
            _make_source_ref(document_path="input/\x00bad.pdf"),
            _make_source_ref(document_sha256="A" * 64),  # uppercase rejected
            _make_source_ref(document_sha256="short"),
            _make_source_ref(entity_handle="ZZZZ"),
            _make_source_ref(quoted_text="x" * (ac.MAX_QUOTED_TEXT_LEN + 1)),
            _make_source_ref(sheet_name="   "),
        ]
        for ref in cases:
            with self.subTest(ref=str(ref)[:80]):
                with self.assertRaises(ac.ArtifactValidationError):
                    ac.validate_source_reference(ref)

    # Item 13: Invalid PDF page_number
    def test_invalid_pdf_page_number(self):
        for bad_page in (0, -1, True, False, "3", 1.5):
            with self.subTest(page_number=bad_page):
                with self.assertRaises(ac.ArtifactValidationError):
                    ac.validate_source_reference(_make_source_ref(page_number=bad_page))
        ac.validate_source_reference(_make_source_ref(page_number=None))
        ac.validate_source_reference(_make_source_ref(page_number=1))

    # Item 14: Invalid and valid Excel cell_reference
    def test_excel_cell_reference_validation(self):
        for good in ("C5", "A1", "AA10", "A1:D10", None):
            with self.subTest(good=good):
                ac.validate_source_reference(_make_excel_ref(cell_reference=good))
        for bad in ("5C", "A0", "invalid", "A1:", ":B2", "A1:B0", 5):
            with self.subTest(bad=bad):
                with self.assertRaises(ac.ArtifactValidationError):
                    ac.validate_source_reference(_make_excel_ref(cell_reference=bad))

    # Item 15: Invalid issue severity and fields
    def test_issue_validation(self):
        ac.validate_issue(_make_issue())
        cases = [
            "not-a-dict",
            _make_issue(severity="blocking"),
            _make_issue(severity="FATAL"),
            _make_issue(code="lowercase_code"),
            _make_issue(code="123_BAD"),
            _make_issue(resolution_required="true"),
            _make_issue(unexpected_field=1),
            _make_issue(message=""),
        ]
        for bad_issue in cases:
            with self.subTest(issue=bad_issue):
                with self.assertRaises(ac.ArtifactValidationError):
                    ac.validate_issue(bad_issue)

    # Item 16: Invalid provenance label
    def test_invalid_provenance_label(self):
        for bad_prov in ("ASSUMED", "GUESSED", "extracted", None, 123):
            data = _make_document_extraction_data(
                extracted_values=[{"field_name": "cover", "value": 50, "provenance": bad_prov}]
            )
            with self.subTest(provenance=bad_prov):
                with self.assertRaises(ac.ArtifactValidationError):
                    ac.validate_artifact_envelope(_make_envelope("document_extraction", data))

    # Item 17: INFERRED is never automatically APPROVED
    def test_inferred_is_not_approved_provenance(self):
        self.assertTrue(ac.is_approved_provenance("APPROVED"))
        for label in ac.PROVENANCE_LABELS - {"APPROVED"}:
            self.assertFalse(ac.is_approved_provenance(label))
        self.assertFalse(ac.is_approved_provenance("INFERRED"))

    # Item 18: CONFLICTING values preserve >= 2 source references
    def test_conflicting_values_require_two_source_references(self):
        bad_empty = _make_document_extraction_data(
            conflicting_values=[{"field_name": "cover", "values": [40, 50], "source_references": []}]
        )
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(_make_envelope("document_extraction", bad_empty))

        bad_one = _make_document_extraction_data(
            conflicting_values=[
                {"field_name": "cover", "values": [40, 50], "source_references": [_make_source_ref()]}
            ]
        )
        with self.assertRaises(ac.ArtifactValidationError):
            ac.validate_artifact_envelope(_make_envelope("document_extraction", bad_one))

        good_two = _make_document_extraction_data(
            conflicting_values=[
                {
                    "field_name": "cover",
                    "values": [40, 50],
                    "source_references": [_make_source_ref(), _make_excel_ref()],
                }
            ]
        )
        env = _make_envelope("document_extraction", good_two, status="CONFLICT", requires_human_review=True)
        ac.validate_artifact_envelope(env)
        # Ensure original fixture wasn't mutated by validator
        self.assertEqual(len(copy.deepcopy(env)["data"]["conflicting_values"][0]["source_references"]), 2)


if __name__ == "__main__":
    unittest.main()
