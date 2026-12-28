"""Tests for .opencode/tools/artifact_io.py (unittest & pytest compatible)."""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".opencode" / "tools"))

import artifact_contracts as ac  # noqa: E402
import artifact_io as aio  # noqa: E402
import file_integrity as fi  # noqa: E402
import job_manager as jm  # noqa: E402


def _make_valid_artifact(job_id: str, sha: str) -> dict:
    return ac.build_artifact_envelope(
        artifact_type="cad_inspection",
        artifact_id="art_cad_001",
        job_id=job_id,
        agent="cad",
        stage="cad_inspection",
        status="COMPLETED",
        summary="Read-only inspection complete.",
        data={
            "source_drawing": "input/footing.dxf",
            "file_format": "dxf",
            "dxf_version": "AC1032",
            "units": {"insunits": 4, "name": "mm"},
            "layers": [{"name": "0"}],
            "layouts": ["Model"],
            "blocks": [],
            "entity_summary": {"LWPOLYLINE": 1},
            "unsupported_entities": [],
            "inspection_warnings": [],
        },
        source_references=[
            {
                "source_id": "src_dxf",
                "document_path": "input/footing.dxf",
                "document_sha256": sha,
                "entity_handle": "10A",
            }
        ],
        requires_human_review=True,
        created_at="2026-12-28T10:00:00+00:00",
    )


class TestArtifactIO(unittest.TestCase):
    def _init_job(self, td: str):
        tdp = Path(td)
        src_dir = tdp / "src"
        jobs_root = tdp / "jobs"
        src_dir.mkdir()
        dxf = src_dir / "footing.dxf"
        pdf = src_dir / "schedule.pdf"
        dxf.write_bytes(b"0\nSECTION\n2\nEOF\n")
        pdf.write_bytes(b"%PDF-1.4\n%synthetic\n")
        res = jm.initialize_job(
            drawing_path=dxf,
            document_paths=[pdf],
            job_id="job_stage21",
            jobs_root=jobs_root,
        )
        return tdp, jobs_root, Path(res["job_dir"]), dxf, pdf, res["manifest"]

    # Item 19: Invalid JSON input on read and CLI write
    def test_invalid_json_rejected_on_read_and_cli_write(self):
        with tempfile.TemporaryDirectory() as td:
            tdp, jobs_root, job_dir, _dxf, _pdf, _manifest = self._init_job(td)
            bad_json = tdp / "bad.json"
            bad_json.write_text("{not valid json", encoding="utf-8")

            with self.assertRaises(ac.ArtifactValidationError):
                aio.read_artifact(bad_json)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = aio.main([
                    "write",
                    "--input", str(bad_json),
                    "--job", "job_stage21",
                    "--output", "artifacts/cad_inspection.json",
                    "--jobs-root", str(jobs_root),
                ])
            self.assertNotEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error_type"], "ARTIFACT_VALIDATION_ERROR")
            self.assertFalse((job_dir / "artifacts" / "cad_inspection.json").exists())

    # Item 20 & Item 25: Safe write into artifacts/, reports/, logs/ + SHA-256 correctness
    def test_safe_write_into_allowed_subdirs_and_sha256_matches_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            _tdp, jobs_root, job_dir, dxf, _pdf, _manifest = self._init_job(td)
            art = _make_valid_artifact("job_stage21", fi.sha256_file(dxf))

            for rel in (
                "artifacts/cad_inspection.json",
                "reports/repair_report.json",
                "logs/event_001.json",
            ):
                with self.subTest(rel=rel):
                    res = aio.write_artifact(art, "job_stage21", rel, jobs_root=jobs_root)
                    self.assertTrue(res["ok"])
                    written_path = Path(res["path"])
                    raw = written_path.read_bytes()
                    expected_sha = hashlib.sha256(raw).hexdigest()
                    self.assertEqual(res["sha256"], expected_sha)
                    self.assertEqual(res["size_bytes"], len(raw))
                    self.assertEqual(res["relative_path"], rel)

                    read_res = aio.read_artifact(written_path, expected_job_id="job_stage21", job_dir=job_dir)
                    self.assertEqual(read_res["sha256"], expected_sha)
                    self.assertEqual(read_res["artifact"]["artifact_id"], "art_cad_001")

    # Item 21: Path traversal, disallowed subdir, non-.json extension, and symlink rejection
    def test_path_traversal_and_disallowed_destinations_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            tdp, jobs_root, job_dir, dxf, _pdf, _manifest = self._init_job(td)
            art = _make_valid_artifact("job_stage21", fi.sha256_file(dxf))

            bad_paths = [
                "../escape.json",
                "artifacts/../../escape.json",
                str(tdp / "abs.json"),
                "working/temp.json",
                "output/out.json",
                "root_level.json",
                "artifacts/not_json.txt",
            ]
            for rel in bad_paths:
                with self.subTest(rel=rel):
                    with self.assertRaises((fi.UnsafePathError, fi.ProtectedPathError, fi.IntegrityError)):
                        aio.write_artifact(art, "job_stage21", rel, jobs_root=jobs_root)

            # Symlink inside artifacts/ pointing outside / to protected input
            sym_path = job_dir / "artifacts" / "sym.json"
            os.symlink(job_dir / "input" / "footing.dxf", sym_path)
            with self.assertRaises((fi.UnsafePathError, fi.ProtectedPathError, fi.IntegrityError)):
                aio.write_artifact(art, "job_stage21", "artifacts/sym.json", jobs_root=jobs_root, allow_existing=True)

    # Item 22: Protected inputs and reserved manifest files cannot be overwritten
    def test_protected_input_and_manifest_overwrite_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            _tdp, jobs_root, job_dir, dxf, _pdf, _manifest = self._init_job(td)
            orig_dxf_hash = fi.sha256_file(dxf)
            manifest_before = (job_dir / jm.MANIFEST_REL_PATH).read_bytes()
            art = _make_valid_artifact("job_stage21", orig_dxf_hash)

            for rel in (
                "input/footing.dxf",
                "input/documents/schedule.pdf",
                jm.MANIFEST_REL_PATH,
                jm.MANIFEST_LOCK_REL_PATH,
                "reports/job_manifest.json",
                "logs/.job_manifest.lock",
            ):
                with self.subTest(rel=rel):
                    with self.assertRaises((fi.ProtectedPathError, fi.UnsafePathError, fi.IntegrityError)):
                        aio.write_artifact(
                            art,
                            "job_stage21",
                            rel,
                            jobs_root=jobs_root,
                            allow_existing=True,
                        )

            self.assertEqual(fi.sha256_file(dxf), orig_dxf_hash)
            self.assertEqual((job_dir / jm.MANIFEST_REL_PATH).read_bytes(), manifest_before)

    # Item 23: Existing artifact overwrite rejection unless allow_existing=True
    def test_existing_artifact_overwrite_policy(self):
        with tempfile.TemporaryDirectory() as td:
            _tdp, jobs_root, job_dir, dxf, _pdf, _manifest = self._init_job(td)
            art1 = _make_valid_artifact("job_stage21", fi.sha256_file(dxf))
            art2 = dict(art1, summary="Updated inspection summary.")

            res1 = aio.write_artifact(art1, "job_stage21", "artifacts/cad.json", jobs_root=jobs_root)
            with self.assertRaises(FileExistsError):
                aio.write_artifact(art2, "job_stage21", "artifacts/cad.json", jobs_root=jobs_root)

            # Original file untouched after rejected overwrite
            read_after = aio.read_artifact(res1["path"])
            self.assertEqual(read_after["artifact"]["summary"], art1["summary"])

            # Explicit overwrite succeeds
            res2 = aio.write_artifact(
                art2,
                "job_stage21",
                "artifacts/cad.json",
                jobs_root=jobs_root,
                allow_existing=True,
            )
            self.assertNotEqual(res1["sha256"], res2["sha256"])
            self.assertEqual(aio.read_artifact(res2["path"])["artifact"]["summary"], art2["summary"])

    # Item 24: Atomic write failure leaves no partial file or temp file
    def test_atomic_write_failure_leaves_no_partial_or_temp_files(self):
        with tempfile.TemporaryDirectory() as td:
            _tdp, jobs_root, job_dir, dxf, _pdf, _manifest = self._init_job(td)
            art = _make_valid_artifact("job_stage21", fi.sha256_file(dxf))
            target = job_dir / "artifacts" / "cad_fail.json"
            before = set((job_dir / "artifacts").iterdir())

            with mock.patch("file_integrity.os.fsync", side_effect=OSError("simulated disk full")):
                with self.assertRaises(OSError):
                    aio.write_artifact(art, "job_stage21", "artifacts/cad_fail.json", jobs_root=jobs_root)

            self.assertFalse(target.exists())
            after = set((job_dir / "artifacts").iterdir())
            self.assertEqual(before, after)

    # Item 26: Unsupported schema_version on read
    def test_unsupported_schema_version_on_read_and_cli(self):
        with tempfile.TemporaryDirectory() as td:
            tdp, _jobs_root, _job_dir, dxf, _pdf, _manifest = self._init_job(td)
            art = _make_valid_artifact("job_stage21", fi.sha256_file(dxf))
            art["schema_version"] = "9.9"
            p = tdp / "future.json"
            p.write_text(json.dumps(art), encoding="utf-8")

            with self.assertRaises(ac.UnsupportedSchemaVersionError):
                aio.read_artifact(p)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = aio.main(["validate", str(p)])
            self.assertEqual(rc, 1)
            out = json.loads(buf.getvalue())
            self.assertFalse(out["ok"])
            self.assertEqual(out["error_type"], "UNSUPPORTED_SCHEMA_VERSION")

    # Item 27: Validation happens before writing (invalid artifact never creates target file)
    def test_validation_runs_before_writing(self):
        with tempfile.TemporaryDirectory() as td:
            _tdp, jobs_root, job_dir, dxf, _pdf, _manifest = self._init_job(td)
            bad_art = _make_valid_artifact("job_stage21", fi.sha256_file(dxf))
            bad_art["status"] = "NOT_A_STATUS"

            with self.assertRaises(ac.ArtifactValidationError):
                aio.write_artifact(bad_art, "job_stage21", "artifacts/never_created.json", jobs_root=jobs_root)

            self.assertFalse((job_dir / "artifacts" / "never_created.json").exists())

    def test_job_id_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            _tdp, jobs_root, job_dir, dxf, _pdf, _manifest = self._init_job(td)
            wrong_job_art = _make_valid_artifact("different_job", fi.sha256_file(dxf))

            with self.assertRaises(ac.ArtifactValidationError):
                aio.write_artifact(wrong_job_art, "job_stage21", "artifacts/wrong.json", jobs_root=jobs_root)
            self.assertFalse((job_dir / "artifacts" / "wrong.json").exists())

    def test_cli_write_validate_inspect_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            tdp, jobs_root, job_dir, dxf, _pdf, _manifest = self._init_job(td)
            src_json = tdp / "payload.json"
            art = _make_valid_artifact("job_stage21", fi.sha256_file(dxf))
            src_json.write_text(json.dumps(art), encoding="utf-8")

            # write
            buf_w = io.StringIO()
            with redirect_stdout(buf_w):
                rc_w = aio.main([
                    "write",
                    "--input", str(src_json),
                    "--job", "job_stage21",
                    "--output", "artifacts/cad_inspection.json",
                    "--jobs-root", str(jobs_root),
                ])
            self.assertEqual(rc_w, 0)
            out_w = json.loads(buf_w.getvalue())
            self.assertTrue(out_w["ok"])

            # validate
            buf_v = io.StringIO()
            with redirect_stdout(buf_v):
                rc_v = aio.main([
                    "validate",
                    out_w["path"],
                    "--job-id", "job_stage21",
                    "--type", "cad_inspection",
                    "--job-dir", str(job_dir),
                ])
            self.assertEqual(rc_v, 0)
            out_v = json.loads(buf_v.getvalue())
            self.assertTrue(out_v["ok"])
            self.assertEqual(out_v["sha256"], out_w["sha256"])

            # inspect
            buf_i = io.StringIO()
            with redirect_stdout(buf_i):
                rc_i = aio.main(["inspect", out_w["path"], "--job-dir", str(job_dir)])
            self.assertEqual(rc_i, 0)
            out_i = json.loads(buf_i.getvalue())
            self.assertTrue(out_i["ok"])
            self.assertEqual(out_i["artifact_id"], "art_cad_001")
            self.assertEqual(out_i["source_reference_count"], 1)
            self.assertEqual(out_i["issue_count"], 0)


if __name__ == "__main__":
    unittest.main()
