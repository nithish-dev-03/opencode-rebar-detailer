"""Tests for .opencode/tools/file_integrity.py (unittest & pytest compatible)."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".opencode" / "tools"))

import file_integrity as fi  # noqa: E402


class TestFileIntegrity(unittest.TestCase):
    def test_sha256_correctness_and_large_streaming(self):
        with tempfile.TemporaryDirectory() as td:
            # 2.5 MiB synthetic binary payload (> 2 x 1 MiB default streaming chunks)
            data = (b"REBAR_STREAM_TEST_" * 150000)[: int(2.5 * 1024 * 1024)]
            f = Path(td) / "large.dxf"
            f.write_bytes(data)
            expected = hashlib.sha256(data).hexdigest()

            self.assertEqual(fi.sha256_file(f), expected)
            self.assertEqual(fi.sha256_file(f, chunk_size=65536), expected)

    def test_sha256_rejects_missing_and_directory(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(FileNotFoundError):
                fi.sha256_file(Path(td) / "missing.dxf")
            with self.assertRaises(fi.IntegrityError):
                fi.sha256_file(Path(td))

    def test_verify_snapshot_verified_modified_deleted_size_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "sample.dxf"
            f.write_bytes(b"original-bytes")
            digest = fi.sha256_file(f)

            ok = fi.verify_file_snapshot(f, digest, len(b"original-bytes"))
            self.assertTrue(ok["ok"])
            self.assertEqual(ok["status"], "VERIFIED")

            bad_size = fi.verify_file_snapshot(f, digest, 999)
            self.assertFalse(bad_size["ok"])
            self.assertEqual(bad_size["status"], "SIZE_MISMATCH")

            f.write_bytes(b"tampered-bytes")
            mod = fi.verify_file_snapshot(f, digest, len(b"original-bytes"))
            self.assertFalse(mod["ok"])
            self.assertEqual(mod["status"], "MODIFIED")

            f.unlink()
            miss = fi.verify_file_snapshot(f, digest)
            self.assertFalse(miss["ok"])
            self.assertEqual(miss["status"], "MISSING")

    def test_validate_existing_file_extensions_and_symlinks(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "allowed"
            outside = Path(td) / "outside"
            root.mkdir()
            outside.mkdir()
            good = root / "plan.dxf"
            good.write_bytes(b"dxf")
            bad_ext = root / "notes.txt"
            bad_ext.write_bytes(b"txt")
            ext_file = outside / "secret.dxf"
            ext_file.write_bytes(b"secret")
            esc_link = root / "escape.dxf"
            os.symlink(ext_file, esc_link)
            broken_link = root / "broken.dxf"
            os.symlink(root / "nope.dxf", broken_link)

            self.assertEqual(
                fi.validate_existing_file(good, allowed_extensions=(".dxf", ".dwg"), allowed_root=root),
                good.resolve(),
            )
            with self.assertRaises(fi.IntegrityError):
                fi.validate_existing_file(bad_ext, allowed_extensions=(".dxf", ".dwg"))
            with self.assertRaises(fi.UnsafePathError):
                fi.validate_existing_file(esc_link, allowed_extensions=(".dxf",), allowed_root=root)
            with self.assertRaises(FileNotFoundError):
                fi.validate_existing_file(broken_link, allowed_extensions=(".dxf",))

    def test_output_path_validation_rejects_traversal_symlinks_and_protected(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            job = tdp / "job1"
            for sub in ("input", "input/documents", "working", "artifacts", "output"):
                (job / sub).mkdir(parents=True)
            orig = tdp / "orig.dxf"
            orig.write_bytes(b"source")
            job_copy = job / "input" / "orig.dxf"
            job_copy.write_bytes(b"source")

            # Valid separate output inside output/
            safe = fi.validate_output_path(
                job / "output" / "detail.dxf",
                job,
                protected_paths=[orig, job_copy],
                allowed_extensions=(".dxf", ".dwg"),
            )
            self.assertEqual(safe, (job / "output" / "detail.dxf").resolve())

            # Relative filename inside output/
            safe_rel = fi.validate_output_path("detail_rel.dxf", job, allowed_extensions=(".dxf",))
            self.assertEqual(safe_rel, (job / "output" / "detail_rel.dxf").resolve())

            # Traversal rejected
            with self.assertRaises(fi.UnsafePathError):
                fi.validate_output_path("../input/orig.dxf", job)

            # Outside output/ rejected
            with self.assertRaises(fi.UnsafePathError):
                fi.validate_output_path(job / "working" / "out.dxf", job)

            # Protected original rejected
            with self.assertRaises(fi.ProtectedPathError):
                fi.validate_output_path(orig, job, protected_paths=[orig, job_copy])

            # Symlink alias inside output/ pointing at original rejected
            alias = job / "output" / "alias.dxf"
            os.symlink(orig, alias)
            with self.assertRaises(fi.ProtectedPathError):
                fi.validate_output_path(alias, job, protected_paths=[orig, job_copy])

            # Symlinked directory inside output/ pointing outside rejected
            outside_dir = tdp / "outside_dir"
            outside_dir.mkdir()
            dir_link = job / "output" / "sub"
            os.symlink(outside_dir, dir_link)
            with self.assertRaises(fi.UnsafePathError):
                fi.validate_output_path(dir_link / "x.dxf", job)

            # Directory itself rejected
            with self.assertRaises(fi.UnsafePathError):
                fi.validate_output_path(job / "output", job)

            # Unsupported extension rejected
            with self.assertRaises(fi.IntegrityError):
                fi.validate_output_path("out.exe", job, allowed_extensions=(".dxf", ".dwg"))

            # Existing file overwrite rejected by default
            existing = job / "output" / "already.dxf"
            existing.write_bytes(b"old")
            with self.assertRaises(fi.IntegrityError):
                fi.validate_output_path(existing, job, allow_existing=False)
            self.assertEqual(
                fi.validate_output_path(existing, job, allow_existing=True),
                existing.resolve(),
            )

    def test_relative_artifact_path_validation(self):
        with tempfile.TemporaryDirectory() as td:
            job = Path(td) / "job"
            (job / "artifacts").mkdir(parents=True)
            self.assertEqual(
                fi.validate_relative_artifact_path("artifacts/job_manifest.json", job),
                (job / "artifacts/job_manifest.json").resolve(),
            )
            with self.assertRaises(fi.UnsafePathError):
                fi.validate_relative_artifact_path("/etc/passwd", job)
            with self.assertRaises(fi.UnsafePathError):
                fi.validate_relative_artifact_path("../outside.json", job)

    def test_atomic_write_json_prevents_overwrite_when_disallowed(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "manifest.json"
            fi.atomic_write_json(p, {"v": 1}, allow_overwrite=False)
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), {"v": 1})
            with self.assertRaises(FileExistsError):
                fi.atomic_write_json(p, {"v": 2}, allow_overwrite=False)
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), {"v": 1})
            fi.atomic_write_json(p, {"v": 2}, allow_overwrite=True)
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), {"v": 2})

    def test_cli_hash_verify_and_validate_output(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            f = tdp / "a.dxf"
            f.write_bytes(b"abc123")
            digest = fi.sha256_file(f)
            self.assertEqual(fi.main(["hash", str(f)]), 0)
            self.assertEqual(fi.main(["verify-hash", str(f), "--expected-sha256", digest]), 0)
            self.assertEqual(fi.main(["verify-hash", str(f), "--expected-sha256", "0" * 64]), 1)
            job = tdp / "job"
            (job / "output").mkdir(parents=True)
            (job / "input").mkdir(parents=True)
            self.assertEqual(
                fi.main(["validate-output", "res.dxf", "--job-dir", str(job), "--allow-ext", ".dxf,.dwg"]),
                0,
            )
            self.assertEqual(
                fi.main(["validate-output", "../input/a.dxf", "--job-dir", str(job)]),
                1,
            )


if __name__ == "__main__":
    unittest.main()
