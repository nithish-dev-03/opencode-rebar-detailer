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

    def test_atomic_write_failure_leaves_no_partial_dest_or_temp_files(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            dest = tdp / "manifest.json"
            from unittest import mock

            real_fdopen = os.fdopen

            class FailingWriter:
                def __init__(self, fobj):
                    self._f = fobj

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return self._f.__exit__(*args)

                def write(self, data):
                    self._f.write(data[:5])
                    raise OSError("Simulated mid-write disk full")

                def flush(self):
                    self._f.flush()

                def fileno(self):
                    return self._f.fileno()

            with mock.patch("file_integrity.os.fdopen", side_effect=lambda fd, mode: FailingWriter(real_fdopen(fd, mode))):
                with self.assertRaises(OSError):
                    fi.atomic_write_bytes(dest, b'{"hello": "world"}', allow_overwrite=False)

            self.assertFalse(dest.exists(), "Partial destination must never be created on write failure")
            leftovers = [p for p in tdp.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [], f"Temp files not cleaned up: {leftovers}")

    def test_atomic_write_concurrent_no_overwrite(self):
        import threading

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            dest = tdp / "race.json"
            barrier = threading.Barrier(4)
            results = []
            lock = threading.Lock()

            def worker(idx):
                barrier.wait()
                try:
                    fi.atomic_write_json(dest, {"winner": idx}, allow_overwrite=False)
                    outcome = "OK"
                except FileExistsError:
                    outcome = "EXISTS"
                with lock:
                    results.append(outcome)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(results.count("OK"), 1, f"Expected exactly 1 winner, got {results}")
            self.assertEqual(results.count("EXISTS"), 3, f"Expected 3 FileExistsError, got {results}")
            leftovers = [p for p in tdp.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])
            parsed = json.loads(dest.read_text(encoding="utf-8"))
            self.assertIn("winner", parsed)

    def test_input_symlink_policy_and_loop_detection(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            allowed = tdp / "allowed"
            outside = tdp / "outside"
            allowed.mkdir()
            outside.mkdir()
            inside_target = allowed / "real.dxf"
            inside_target.write_bytes(b"real")
            inside_link = allowed / "inside_link.dxf"
            os.symlink(inside_target, inside_link)
            outside_target = outside / "ext.dxf"
            outside_target.write_bytes(b"ext")
            outside_link = allowed / "outside_link.dxf"
            os.symlink(outside_target, outside_link)
            loop_a = allowed / "loop_a.dxf"
            loop_b = allowed / "loop_b.dxf"
            os.symlink(loop_b, loop_a)
            os.symlink(loop_a, loop_b)

            # Default policy without allowed_root rejects symlinks
            with self.assertRaises(fi.UnsafePathError):
                fi.validate_existing_file(inside_link, allowed_extensions=(".dxf",))
            # Symlink strictly inside allowed_root is allowed
            self.assertEqual(
                fi.validate_existing_file(inside_link, allowed_extensions=(".dxf",), allowed_root=allowed),
                inside_target.resolve(),
            )
            # Symlink escaping allowed_root is rejected
            with self.assertRaises(fi.UnsafePathError):
                fi.validate_existing_file(outside_link, allowed_extensions=(".dxf",), allowed_root=allowed)
            # Symlink loop rejected cleanly
            with self.assertRaises(fi.UnsafePathError):
                fi.validate_existing_file(loop_a, allowed_extensions=(".dxf",), allowed_root=allowed)

    def test_toctou_parent_swap_detected_before_publish(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            job = tdp / "job"
            (job / "input").mkdir(parents=True)
            (job / "output").mkdir(parents=True)
            outside = tdp / "outside"
            outside.mkdir()
            sub = job / "output" / "nested"
            sub.mkdir()
            stale_id = fi._dir_identity(sub)
            # Swap directory for symlink pointing outside job output/
            sub.rmdir()
            os.symlink(outside, sub)

            with self.assertRaises(fi.UnsafePathError):
                fi.atomic_write_bytes(sub / "evil.dxf", b"data", allow_overwrite=False, expected_parent_id=stale_id)
            with self.assertRaises(fi.UnsafePathError):
                fi.write_safe_output_bytes(sub / "evil.dxf", b"data", job_dir=job, allowed_extensions=(".dxf",))
            self.assertFalse((outside / "evil.dxf").exists())

    def test_is_path_within_alias(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self.assertTrue(fi.is_path_within(d / "sub" / "f.dxf", d))
            self.assertFalse(fi.is_path_within(d.parent / "other.dxf", d))

    def test_symlink_inspection_fails_closed_on_oserror(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            job = tdp / "job"
            (job / "input").mkdir(parents=True)
            (job / "output").mkdir(parents=True)
            real_lstat = os.lstat
            target = job / "output" / "uninspectable.dxf"

            def deny_lstat(path, *args, **kwargs):
                if Path(path) == target:
                    raise PermissionError(13, "Permission denied", str(path))
                return real_lstat(path, *args, **kwargs)

            with mock.patch("file_integrity.os.lstat", side_effect=deny_lstat):
                with self.assertRaises(fi.UnsafePathError):
                    fi.validate_output_path(target, job)

            with mock.patch("file_integrity.os.lstat", side_effect=deny_lstat):
                with self.assertRaises(fi.UnsafePathError):
                    fi.validate_existing_file(target)

    def test_identity_verification_detects_symlink_substitution_and_inode_replacement(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            payload = b"IDENTICAL_DRAWING_BYTES_0123456789"
            orig = tdp / "source.dxf"
            orig.write_bytes(payload)
            snap = fi.create_file_snapshot(orig)
            self.assertTrue(fi.verify_file_snapshot(orig, snap["sha256"], snap["size_bytes"], snap["identity"])["ok"])

            # 1. Replace with a symlink to another file with identical bytes
            alt = tdp / "alt.dxf"
            alt.write_bytes(payload)
            orig.unlink()
            os.symlink(alt, orig)
            sym_res = fi.verify_file_snapshot(orig, snap["sha256"], snap["size_bytes"], snap["identity"])
            self.assertFalse(sym_res["ok"])
            self.assertEqual(sym_res["status"], "SYMLINK_SUBSTITUTED")

            # 2. Replace with a new regular file (distinct inode) with identical bytes
            # Create replacement before os.replace so ext4/tmpfs does not recycle the freed inode.
            replacement = tdp / "replacement.dxf"
            replacement.write_bytes(payload)
            os.replace(replacement, orig)
            ino_res = fi.verify_file_snapshot(orig, snap["sha256"], snap["size_bytes"], snap["identity"])
            self.assertFalse(ino_res["ok"])
            self.assertEqual(ino_res["status"], "IDENTITY_CHANGED")

            # 3. Missing platform metadata (st_dev/st_ino=None) degrades gracefully
            partial_id = {**snap["identity"], "st_dev": None, "st_ino": None}
            ok_partial = fi.verify_file_snapshot(orig, snap["sha256"], snap["size_bytes"], partial_id)
            self.assertTrue(ok_partial["ok"])
            self.assertEqual(ok_partial["status"], "VERIFIED")


if __name__ == "__main__":
    unittest.main()
