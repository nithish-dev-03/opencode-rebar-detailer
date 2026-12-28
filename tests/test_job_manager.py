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

    def test_original_symlink_substitution_and_copy_replacement_detected(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, _dwg, pdf, *_ = self._create_inputs(src_dir)
            dxf_bytes = dxf.read_bytes()
            res = jm.initialize_job(dxf, [pdf], job_id="id_01", jobs_root=jobs_root)
            job_dir = Path(res["job_dir"])

            # Replace original drawing with a symlink to identical bytes
            alt = tdp / "alt.dxf"
            alt.write_bytes(dxf_bytes)
            dxf.unlink()
            os.symlink(alt, dxf)
            rep1 = jm.verify_job_integrity("id_01", jobs_root=jobs_root)
            self.assertFalse(rep1["ok"])
            self.assertTrue(any(f["status"] == "SYMLINK_SUBSTITUTED" for f in rep1["integrity_failures"]))

            # Replace job input copy with a fresh file (distinct inode) with identical bytes
            copy_p = job_dir / "input" / "footing_plan.dxf"
            replacement = tdp / "copy_replacement.dxf"
            replacement.write_bytes(dxf_bytes)
            os.replace(replacement, copy_p)
            rep2 = jm.verify_job_integrity("id_01", jobs_root=jobs_root, check_originals=False)
            self.assertFalse(rep2["ok"])
            self.assertTrue(any(f["status"] == "IDENTITY_CHANGED" for f in rep2["integrity_failures"]))

    def test_legacy_manifest_without_identity_remains_compatible(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, _dwg, pdf, *_ = self._create_inputs(src_dir)
            jm.initialize_job(dxf, [pdf], job_id="legacy_01", jobs_root=jobs_root)

            mpath = jobs_root / "legacy_01" / "artifacts" / "job_manifest.json"
            m = json.loads(mpath.read_text(encoding="utf-8"))
            m["inputs"]["drawing"].pop("identity", None)
            m["inputs"]["drawing"].pop("copy_identity", None)
            m["inputs"]["documents"][0].pop("identity", None)
            m["inputs"]["documents"][0].pop("copy_identity", None)
            m.pop("last_verified_at", None)
            m.pop("integrity_failures", None)
            fi.atomic_write_json(mpath, m, allow_overwrite=True)

            rep = jm.verify_job_integrity("legacy_01", jobs_root=jobs_root)
            self.assertTrue(rep["ok"])
            self.assertTrue(all(not c["identity_checked"] for c in rep["checks"]))

    def test_concurrent_manifest_updates_preserve_all_fields(self):
        import threading

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, *_ = self._create_inputs(src_dir)
            jm.initialize_job(dxf, job_id="conc_01", jobs_root=jobs_root)

            barrier = threading.Barrier(2)
            errors = []

            def add_field(key, val):
                barrier.wait()
                try:
                    def _upd(cur):
                        cur[key] = val
                        return cur
                    jm.update_job_manifest("conc_01", _upd, jobs_root=jobs_root)
                except Exception as exc:
                    errors.append(exc)

            t1 = threading.Thread(target=add_field, args=("field_a", 1))
            t2 = threading.Thread(target=add_field, args=("field_b", 2))
            t1.start()
            t2.start()
            t1.join()
            t2.join()

            self.assertEqual(errors, [])
            mpath = jobs_root / "conc_01" / "artifacts" / "job_manifest.json"
            final = json.loads(mpath.read_text(encoding="utf-8"))
            self.assertEqual(final.get("field_a"), 1)
            self.assertEqual(final.get("field_b"), 2)

    def test_simultaneous_integrity_verification_and_lock_conflict(self):
        import threading

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, *_ = self._create_inputs(src_dir)
            res = jm.initialize_job(dxf, job_id="sim_01", jobs_root=jobs_root)
            job_dir = Path(res["job_dir"])

            # 1. Simultaneous verify calls obey strict snapshot binding:
            #    exactly one persists on snapshot A; the other gets ManifestConflictError
            #    (never silently overwrites the newer manifest).
            barrier = threading.Barrier(2)
            outcomes = []
            conflicts = []
            other_errors = []

            def run_verify():
                barrier.wait()
                try:
                    r = jm.verify_job_integrity("sim_01", jobs_root=jobs_root)
                    outcomes.append(r["ok"])
                except jm.ManifestConflictError:
                    conflicts.append(True)
                except Exception as exc:
                    other_errors.append(exc)

            t1 = threading.Thread(target=run_verify)
            t2 = threading.Thread(target=run_verify)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
            self.assertEqual(other_errors, [])
            self.assertGreaterEqual(len(outcomes), 1)
            self.assertEqual(len(outcomes) + len(conflicts), 2)
            self.assertTrue(all(outcomes))

            # 2. Optimistic concurrency detects stale manifest SHA-256
            with self.assertRaises(jm.ManifestConflictError):
                jm.update_job_manifest(
                    "sim_01",
                    lambda c: c,
                    jobs_root=jobs_root,
                    expected_manifest_sha256="0" * 64,
                )

            # 3. Lock timeout raises ManifestLockError cleanly
            with jm.manifest_lock(job_dir, timeout_seconds=1.0):
                with self.assertRaises(jm.ManifestLockError):
                    jm.update_job_manifest(
                        "sim_01",
                        lambda c: c,
                        jobs_root=jobs_root,
                        timeout_seconds=0.1,
                    )

    def test_read_manifest_with_digest_single_read_consistency(self):
        import hashlib

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, *_ = self._create_inputs(src_dir)
            res = jm.initialize_job(dxf, job_id="dig_01", jobs_root=jobs_root)
            job_dir = Path(res["job_dir"])
            mpath = job_dir / jm.MANIFEST_REL_PATH
            expected_raw = mpath.read_bytes()
            expected_sha = hashlib.sha256(expected_raw).hexdigest()

            # Confirm sha256_file is NOT called (single read_bytes only)
            with mock.patch.object(jm, "sha256_file", side_effect=AssertionError("Must not reopen manifest!")):
                manifest, digest = jm._read_manifest_with_digest(job_dir)
            self.assertEqual(digest, expected_sha)
            self.assertEqual(manifest["job_id"], "dig_01")

    def test_manifest_change_during_verification_rejects_stale_result(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, _dwg, pdf, *_ = self._create_inputs(src_dir)
            res = jm.initialize_job(dxf, [pdf], job_id="stale_01", jobs_root=jobs_root)
            job_dir = Path(res["job_dir"])
            mpath = job_dir / jm.MANIFEST_REL_PATH

            real_verify_snap = jm.verify_file_snapshot
            injected = {"done": False}

            def mutate_manifest_mid_verify(*args, **kwargs):
                out = real_verify_snap(*args, **kwargs)
                if not injected["done"]:
                    injected["done"] = True
                    # Simulate another process recording a newer FAILED manifest snapshot B
                    def _to_failed(cur):
                        cur["source_integrity"] = "FAILED"
                        cur["status"] = "INTEGRITY_FAILED"
                        cur["integrity_failures"] = [{"target": "newer", "status": "MODIFIED"}]
                        return cur
                    jm.update_job_manifest(job_dir, _to_failed)
                return out

            with mock.patch.object(jm, "verify_file_snapshot", side_effect=mutate_manifest_mid_verify):
                with self.assertRaises(jm.ManifestConflictError):
                    jm.verify_job_integrity("stale_01", jobs_root=jobs_root, persist_status=True)

            # Snapshot B MUST remain intact — stale VERIFIED must never overwrite it!
            after = json.loads(mpath.read_text(encoding="utf-8"))
            self.assertEqual(after["source_integrity"], "FAILED")
            self.assertEqual(after["status"], "INTEGRITY_FAILED")
            self.assertEqual(after["integrity_failures"], [{"target": "newer", "status": "MODIFIED"}])

    def test_unrelated_manifest_update_during_verification_triggers_conflict(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, *_ = self._create_inputs(src_dir)
            res = jm.initialize_job(dxf, job_id="unrel_01", jobs_root=jobs_root)
            job_dir = Path(res["job_dir"])
            mpath = job_dir / jm.MANIFEST_REL_PATH

            real_verify_snap = jm.verify_file_snapshot
            injected = {"done": False}

            def touch_unrelated(*args, **kwargs):
                out = real_verify_snap(*args, **kwargs)
                if not injected["done"]:
                    injected["done"] = True
                    jm.update_job_manifest(job_dir, lambda c: {**c, "note": "updated-by-other-process"})
                return out

            with mock.patch.object(jm, "verify_file_snapshot", side_effect=touch_unrelated):
                with self.assertRaises(jm.ManifestConflictError):
                    jm.verify_job_integrity("unrel_01", jobs_root=jobs_root, persist_status=True)

            after = json.loads(mpath.read_text(encoding="utf-8"))
            self.assertEqual(after.get("note"), "updated-by-other-process")

    def test_identity_metadata_validation_strict_types(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, *_ = self._create_inputs(src_dir)
            res = jm.initialize_job(dxf, job_id="meta_01", jobs_root=jobs_root)
            job_dir = Path(res["job_dir"])
            base_manifest = json.loads((job_dir / jm.MANIFEST_REL_PATH).read_text(encoding="utf-8"))

            def make_copy():
                return json.loads(json.dumps(base_manifest))

            # Null st_dev/st_ino allowed
            m_null = make_copy()
            m_null["inputs"]["drawing"]["identity"]["st_dev"] = None
            m_null["inputs"]["drawing"]["identity"]["st_ino"] = None
            jm.validate_manifest(m_null, job_dir=job_dir)

            # Non-dict identity rejected
            m_bad = make_copy()
            m_bad["inputs"]["drawing"]["identity"] = "not-a-dict"
            with self.assertRaises(jm.JobError):
                jm.validate_manifest(m_bad, job_dir=job_dir)

            # Non-dict copy_identity rejected
            m_bad_copy = make_copy()
            m_bad_copy["inputs"]["drawing"]["copy_identity"] = [1, 2, 3]
            with self.assertRaises(jm.JobError):
                jm.validate_manifest(m_bad_copy, job_dir=job_dir)

            # Non-bool is_symlink rejected
            m_sym = make_copy()
            m_sym["inputs"]["drawing"]["identity"]["is_symlink"] = "false"
            with self.assertRaises(jm.JobError):
                jm.validate_manifest(m_sym, job_dir=job_dir)

            # Non-string resolved_path rejected
            m_rp = make_copy()
            m_rp["inputs"]["drawing"]["identity"]["resolved_path"] = 123
            with self.assertRaises(jm.JobError):
                jm.validate_manifest(m_rp, job_dir=job_dir)

            # Boolean supplied as integer field rejected
            for field in ("st_dev", "st_ino", "mtime_ns"):
                m_bool = make_copy()
                m_bool["inputs"]["drawing"]["identity"][field] = True
                with self.assertRaises(jm.JobError):
                    jm.validate_manifest(m_bool, job_dir=job_dir)
                m_str = make_copy()
                m_str["inputs"]["drawing"]["identity"][field] = "42"
                with self.assertRaises(jm.JobError):
                    jm.validate_manifest(m_str, job_dir=job_dir)

    def test_cli_reports_manifest_conflict_distinctly(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src_dir = tdp / "src"
            jobs_root = tdp / "jobs"
            src_dir.mkdir()
            dxf, *_ = self._create_inputs(src_dir)
            jm.initialize_job(dxf, job_id="cliconf_01", jobs_root=jobs_root)

            with mock.patch.object(jm, "verify_job_integrity", side_effect=jm.ManifestConflictError("changed")):
                import io
                from contextlib import redirect_stdout
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = jm.main(["verify", "cliconf_01", "--jobs-root", str(jobs_root)])
                self.assertEqual(rc, 1)
                payload = json.loads(buf.getvalue())
                self.assertEqual(payload["error_type"], "MANIFEST_CONFLICT")


if __name__ == "__main__":
    unittest.main()
