"""Tests for .opencode/tools/job_manager.py (unittest & pytest compatible)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".opencode" / "tools"))

import file_integrity as fi  # noqa: E402
import job_manager as jm  # noqa: E402


class TestJobManager(unittest.TestCase):
    def _create_inputs(self, base: Path):
        dxf = base / "footing_plan.dxf"
        dwg = base / "foundation.dwg"
        pdf = base / "schedule.pdf"
        xlsx = base / "bbs.xlsx"
        xls = base / "legacy_bbs.xls"
        dxf.write_bytes(b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n")
        dwg.write_bytes(b"AC1032_SYNTHETIC_DWG_HEADER")
        pdf.write_bytes(b"%PDF-1.4\n%synthetic\n")
        xlsx.write_bytes(b"PK\x03\x04SYNTHETIC_XLSX")
        xls.write_bytes(b"\xd0\xcf\x11\xe0SYNTHETIC_XLS")
        return dxf, dwg, pdf, xlsx, xls

    def test_init_dxf_and_multiple_documents_preserves_originals_and_names(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, _dwg, pdf, xlsx, xls = self._create_inputs(src_dir)
            orig_hashes = {p: fi.sha256_file(p) for p in (dxf, pdf, xlsx, xls)}

            res = jm.initialize_job(
                drawing_path=dxf,
                document_paths=[pdf, xlsx, xls],
                job_id="job_multi_001",
                jobs_root=jobs_root,
            )
            self.assertTrue(res["ok"])
            job_dir = Path(res["job_dir"])
            manifest = res["manifest"]

            # Required layout
            for sub in ("input", "input/documents", "working", "artifacts", "output", "reports", "logs"):
                self.assertTrue((job_dir / sub).is_dir(), f"Missing {sub}")

            # Original filenames and extensions preserved inside job input/
            self.assertEqual(manifest["inputs"]["drawing"]["job_path"], "input/footing_plan.dxf")
            doc_paths = [d["job_path"] for d in manifest["inputs"]["documents"]]
            self.assertEqual(
                doc_paths,
                ["input/documents/schedule.pdf", "input/documents/bbs.xlsx", "input/documents/legacy_bbs.xls"],
            )

            # Timezone-aware ISO-8601 timestamp
            dt = datetime.fromisoformat(manifest["created_at"])
            self.assertIsNotNone(dt.tzinfo)

            # Original files untouched byte-for-byte
            for p, expected in orig_hashes.items():
                self.assertEqual(fi.sha256_file(p), expected)

            # Manifest written cleanly with no approval record
            self.assertNotIn("approval", manifest)
            self.assertNotIn("approvals", manifest)
            self.assertEqual(manifest["source_integrity"], "VERIFIED")

    def test_init_dwg_drawing(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            _dxf, dwg, pdf, _xlsx, _xls = self._create_inputs(src_dir)

            res = jm.initialize_job(dwg, [pdf], jobs_root=jobs_root, member="F1")
            self.assertTrue(res["ok"])
            self.assertEqual(res["manifest"]["inputs"]["drawing"]["file_type"], "dwg")
            self.assertTrue((Path(res["job_dir"]) / "input" / "foundation.dwg").is_file())

    def test_rejects_missing_files_and_unsupported_extensions(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, _dwg, _pdf, _xlsx, _xls = self._create_inputs(src_dir)
            bad_draw = src_dir / "drawing.png"
            bad_draw.write_bytes(b"png")
            bad_doc = src_dir / "notes.docx"
            bad_doc.write_bytes(b"docx")

            with self.assertRaises(FileNotFoundError):
                jm.initialize_job(src_dir / "missing.dxf", jobs_root=jobs_root)
            with self.assertRaises(fi.IntegrityError):
                jm.initialize_job(bad_draw, jobs_root=jobs_root)
            with self.assertRaises(fi.IntegrityError):
                jm.initialize_job(dxf, [bad_doc], jobs_root=jobs_root)

    def test_rejects_duplicate_job_id_and_invalid_job_id(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, *_ = self._create_inputs(src_dir)

            jm.initialize_job(dxf, job_id="dup_01", jobs_root=jobs_root)
            with self.assertRaises(FileExistsError):
                jm.initialize_job(dxf, job_id="dup_01", jobs_root=jobs_root)
            with self.assertRaises(fi.UnsafePathError):
                jm.initialize_job(dxf, job_id="../escape", jobs_root=jobs_root)

    def test_cleans_up_partial_job_on_initialization_failure(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, _dwg, pdf, *_ = self._create_inputs(src_dir)

            real_copy = jm._copy_regular_file_stream
            calls = {"n": 0}

            def fail_second_copy(src, dst, chunk_size=fi.DEFAULT_CHUNK_SIZE):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError("Simulated disk failure during copy")
                return real_copy(src, dst, chunk_size=chunk_size)

            with mock.patch.object(jm, "_copy_regular_file_stream", side_effect=fail_second_copy):
                with self.assertRaises(OSError):
                    jm.initialize_job(dxf, [pdf], job_id="fail_job", jobs_root=jobs_root)

            # No partial job directory should remain!
            self.assertFalse((jobs_root / "fail_job").exists())

    def test_verify_detects_modified_and_deleted_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, _dwg, pdf, *_ = self._create_inputs(src_dir)
            res = jm.initialize_job(dxf, [pdf], job_id="ver_01", jobs_root=jobs_root)
            job_dir = Path(res["job_dir"])

            # Working copy isolation: mutating working/ leaves integrity VERIFIED!
            (job_dir / "working" / "scratch.dxf").write_bytes(b"working-edits")
            ok = jm.verify_job_integrity("ver_01", jobs_root=jobs_root)
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["source_integrity"], "VERIFIED")

            # Modifying job input copy is detected
            (job_dir / "input" / "footing_plan.dxf").write_bytes(b"CORRUPTED")
            bad = jm.verify_job_integrity("ver_01", jobs_root=jobs_root)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["source_integrity"], "FAILED")
            self.assertTrue(any("MODIFIED" in c["status"] for c in bad["checks"]))

            # Deleting original document is detected
            pdf.unlink()
            bad2 = jm.verify_job_integrity("ver_01", jobs_root=jobs_root)
            self.assertFalse(bad2["ok"])
            self.assertTrue(any("MISSING" in c["status"] for c in bad2["checks"]))

    def test_validate_output_path_against_job_inputs_and_symlinks(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, *_ = self._create_inputs(src_dir)
            res = jm.initialize_job(dxf, job_id="out_01", jobs_root=jobs_root)
            job_dir = Path(res["job_dir"])

            ok = jm.validate_job_output_path("out_01", "footing_detail.dxf", jobs_root=jobs_root)
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["relative_output_path"], "output/footing_detail.dxf")

            with self.assertRaises(fi.ProtectedPathError):
                jm.validate_job_output_path("out_01", dxf, jobs_root=jobs_root)

            with self.assertRaises(fi.ProtectedPathError):
                jm.validate_job_output_path("out_01", job_dir / "input" / "footing_plan.dxf", jobs_root=jobs_root)

            link = job_dir / "output" / "sneaky.dxf"
            os.symlink(dxf, link)
            with self.assertRaises(fi.ProtectedPathError):
                jm.validate_job_output_path("out_01", link, jobs_root=jobs_root)

    def test_rejects_duplicate_document_filenames(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            d1 = tdp / "d1"
            d2 = tdp / "d2"
            d1.mkdir()
            d2.mkdir()
            dxf = d1 / "a.dxf"
            dxf.write_bytes(b"dxf")
            p1 = d1 / "sched.pdf"
            p2 = d2 / "sched.pdf"
            p1.write_bytes(b"%PDF-1")
            p2.write_bytes(b"%PDF-2")
            with self.assertRaises(jm.JobError):
                jm.initialize_job(dxf, [p1, p2], jobs_root=tdp / "jobs")

    def test_rejects_corrupt_manifest_and_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, _dwg, pdf, *_ = self._create_inputs(src_dir)

            rc = jm.main([
                "init",
                "--drawing", str(dxf),
                "--doc", str(pdf),
                "--job-id", "cli_01",
                "--jobs-root", str(jobs_root),
            ])
            self.assertEqual(rc, 0)
            self.assertEqual(jm.main(["inspect", "cli_01", "--jobs-root", str(jobs_root)]), 0)
            self.assertEqual(jm.main(["verify", "cli_01", "--jobs-root", str(jobs_root)]), 0)
            self.assertEqual(
                jm.main(["validate-output", "cli_01", "--output", "out.dxf", "--jobs-root", str(jobs_root)]),
                0,
            )
            self.assertEqual(
                jm.main(["validate-output", "cli_01", "--output", str(dxf), "--jobs-root", str(jobs_root)]),
                1,
            )

            # Corrupt manifest fails validation
            mpath = jobs_root / "cli_01" / "artifacts" / "job_manifest.json"
            bad = json.loads(mpath.read_text(encoding="utf-8"))
            bad["created_at"] = "2026-12-28T12:00:00"  # missing timezone!
            mpath.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(jm.JobError):
                jm.inspect_job("cli_01", jobs_root=jobs_root)

    def test_manifest_persists_integrity_status_and_preserves_fields(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, _dwg, pdf, xlsx, _xls = self._create_inputs(src_dir)
            jm.initialize_job(dxf, [pdf, xlsx], job_id="persist_01", jobs_root=jobs_root)

            mpath = jobs_root / "persist_01" / "artifacts" / "job_manifest.json"
            data = json.loads(mpath.read_text(encoding="utf-8"))
            data["custom_meta"] = {"note": "keep-me"}
            fi.atomic_write_json(mpath, data, allow_overwrite=True)

            # Modify 1 of 2 documents (original replaced with new bytes)
            xlsx.write_bytes(b"REPLACED_XLSX_CONTENT_LONGER")
            rep = jm.verify_job_integrity("persist_01", jobs_root=jobs_root, persist_status=True)
            self.assertFalse(rep["ok"])
            self.assertEqual(rep["source_integrity"], "FAILED")
            self.assertTrue(rep["manifest_updated"])
            self.assertGreaterEqual(len(rep["integrity_failures"]), 1)

            after = json.loads(mpath.read_text(encoding="utf-8"))
            self.assertEqual(after["schema_version"], "1.0")
            self.assertEqual(after["source_integrity"], "FAILED")
            self.assertEqual(after["status"], "INTEGRITY_FAILED")
            self.assertEqual(after["custom_meta"], {"note": "keep-me"})
            self.assertIsNotNone(datetime.fromisoformat(after["last_verified_at"]).tzinfo)
            self.assertTrue(any(f["target"] == "original:documents[1]" for f in after["integrity_failures"]))

    def test_require_job_integrity_and_write_job_output_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, _dwg, pdf, *_ = self._create_inputs(src_dir)
            jm.initialize_job(dxf, [pdf], job_id="guard_01", jobs_root=jobs_root)

            # Intact job succeeds and writes safely inside output/
            wres = jm.write_job_output_bytes(
                "guard_01", "detail.dxf", b"0\nEOF\n", jobs_root=jobs_root
            )
            self.assertTrue(wres["ok"])
            self.assertEqual(wres["relative_output_path"], "output/detail.dxf")

            # Tamper original drawing -> blocking guard refuses simulated processing!
            dxf.write_bytes(b"TAMPERED_ORIGINAL")
            with self.assertRaises(fi.HashMismatchError) as ctx:
                jm.require_job_integrity("guard_01", jobs_root=jobs_root)
            self.assertIsNotNone(ctx.exception.report)
            self.assertFalse(ctx.exception.report["ok"])

            with self.assertRaises(fi.HashMismatchError):
                jm.write_job_output_bytes("guard_01", "second.dxf", b"0\nEOF\n", jobs_root=jobs_root)
            self.assertFalse((jobs_root / "guard_01" / "output" / "second.dxf").exists())

    def test_manifest_update_failure_raises_clearly(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, *_ = self._create_inputs(src_dir)
            jm.initialize_job(dxf, job_id="mfail_01", jobs_root=jobs_root)

            with mock.patch.object(jm, "atomic_write_json", side_effect=OSError("disk read-only")):
                with self.assertRaises(OSError):
                    jm.verify_job_integrity("mfail_01", jobs_root=jobs_root, persist_status=True)


if __name__ == "__main__":
    unittest.main()
