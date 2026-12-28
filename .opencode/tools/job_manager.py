#!/usr/bin/env python3
"""Filesystem-based job workspace manager and manifest CLI (Phase 4 — Stage 1.1).

Creates isolated job workspaces under ``.tmp/jobs/<job_id>/``:

    .tmp/jobs/<job_id>/
        input/
            <drawing_filename>
            documents/
                <document_filename>
        working/
        artifacts/
            job_manifest.json
        output/
        reports/
        logs/

Original user-provided files are NEVER modified. All internal artifact paths
stored in ``job_manifest.json`` are relative POSIX paths, manifests are written
atomically with overwrite protection, and ``verify_job_integrity()`` persists
``source_integrity``, ``last_verified_at``, and structured failure details
without changing ``schema_version``.

NOT YET INTEGRATED into legacy ``request_pipeline.py`` (deferred to later stages).
Approval records are intentionally out of scope for Stage 1.1.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from file_integrity import (  # noqa: E402
    DEFAULT_CHUNK_SIZE,
    SUPPORTED_DOCUMENT_EXTENSIONS,
    SUPPORTED_DRAWING_EXTENSIONS,
    HashMismatchError,
    IntegrityError,
    UnsafePathError,
    _fsync_directory,
    assert_within_directory,
    atomic_write_json,
    capture_file_identity,
    sha256_file,
    validate_existing_file,
    validate_output_path,
    validate_relative_artifact_path,
    verify_file_snapshot,
    write_safe_output_bytes,
)

SCHEMA_VERSION = "1.0"
DEFAULT_JOBS_ROOT = PROJECT_ROOT / ".tmp" / "jobs"
MANIFEST_REL_PATH = "artifacts/job_manifest.json"
MANIFEST_LOCK_REL_PATH = "artifacts/.job_manifest.lock"
DEFAULT_LOCK_TIMEOUT_SECONDS = 5.0
JOB_SUBDIRS = (
    "input",
    "input/documents",
    "working",
    "artifacts",
    "output",
    "reports",
    "logs",
)
VALID_JOB_STATUSES = frozenset({
    "INITIALIZED",
    "INTEGRITY_FAILED",
    "IN_PROGRESS",
    "COMPLETED",
    "FAILED",
    "BLOCKED",
})
VALID_INTEGRITY_STATES = frozenset({"VERIFIED", "FAILED"})
JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
REQUIRED_MANIFEST_KEYS = (
    "schema_version",
    "job_id",
    "status",
    "created_at",
    "inputs",
    "source_integrity",
)
REQUIRED_INPUT_KEYS = (
    "original_path",
    "job_path",
    "file_type",
    "size_bytes",
    "sha256",
)


class JobError(IntegrityError):
    """Raised when job workspace initialization or manifest validation fails."""


class ManifestLockError(JobError):
    """Raised when the manifest lock cannot be acquired before timeout."""


class ManifestConflictError(JobError):
    """Raised when optimistic concurrency detects an unexpected manifest change."""


# --------------------------------------------------------------------------
# Manifest locking (POSIX flock; O_EXCL fallback on non-POSIX)
# --------------------------------------------------------------------------
@contextmanager
def manifest_lock(
    job_dir: Path,
    timeout_seconds: float = DEFAULT_LOCK_TIMEOUT_SECONDS,
    poll_interval: float = 0.05,
) -> Iterator[None]:
    """Serialize manifest read-modify-write cycles safely across processes.

    On POSIX, uses ``fcntl.flock`` on a persistent sibling lock file so the
    kernel automatically releases the lock if a process crashes (no stale locks).
    On non-POSIX platforms lacking ``fcntl``, falls back to ``O_CREAT | O_EXCL``
    (note: a hard crash on non-POSIX may leave a lock file requiring manual removal).
    """
    lock_path = validate_relative_artifact_path(MANIFEST_LOCK_REL_PATH, job_dir)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))

    if fcntl is not None:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        acquired = False
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise ManifestLockError(
                            f"Timed out after {timeout_seconds:.2f}s waiting for manifest lock '{lock_path}'."
                        ) from None
                    time.sleep(poll_interval)
                except OSError as exc:
                    if exc.errno in (errno.EAGAIN, errno.EACCES):
                        if time.monotonic() >= deadline:
                            raise ManifestLockError(
                                f"Timed out after {timeout_seconds:.2f}s waiting for manifest lock '{lock_path}'."
                            ) from None
                        time.sleep(poll_interval)
                    else:
                        raise ManifestLockError(f"Failed acquiring manifest lock '{lock_path}': {exc}") from exc
            yield
        finally:
            if acquired:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            os.close(fd)
        return

    # Non-POSIX fallback (exclusive lockfile creation)
    acquired_fd: int | None = None
    while True:
        try:
            acquired_fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise ManifestLockError(
                    f"Timed out after {timeout_seconds:.2f}s waiting for manifest lock '{lock_path}'."
                ) from None
            time.sleep(poll_interval)
    try:
        yield
    finally:
        if acquired_fd is not None:
            os.close(acquired_fd)
        lock_path.unlink(missing_ok=True)


def _read_manifest_with_digest(job_dir: Path) -> tuple[dict[str, Any], str]:
    """Read manifest bytes once, validate JSON, and hash those exact same bytes."""
    manifest_path = validate_relative_artifact_path(MANIFEST_REL_PATH, job_dir)
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Job manifest not found: {manifest_path}")
    raw = manifest_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise JobError(f"Job manifest is invalid JSON ({manifest_path}): {exc}") from exc
    validate_manifest(manifest, job_dir=job_dir)
    return manifest, digest


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_slug(text: str, max_len: int = 32) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", str(text or "")).strip("_")
    return (slug or "job")[:max_len]


def generate_job_id(drawing_path: str | Path, member: str | None = None) -> str:
    """Generate a collision-safe, sortable job ID."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    stem = _safe_slug(Path(drawing_path).stem, max_len=24)
    part = f"-{_safe_slug(member, max_len=12)}" if member else ""
    short = uuid.uuid4().hex[:8]
    return f"{ts}-{stem}{part}-{short}"


def validate_job_id(job_id: str) -> str:
    """Validate that ``job_id`` is a safe single directory name."""
    raw = str(job_id or "")
    if "\x00" in raw or "/" in raw or "\\" in raw or ".." in raw:
        raise UnsafePathError(f"Invalid job ID (path characters forbidden): {job_id!r}")
    if not JOB_ID_RE.fullmatch(raw):
        raise JobError(
            f"Invalid job ID {job_id!r}. Allowed: 1-128 characters matching [A-Za-z0-9][A-Za-z0-9._-]*."
        )
    return raw


def _copy_regular_file_stream(src: Path, dst: Path, chunk_size: int = DEFAULT_CHUNK_SIZE) -> None:
    """Atomically copy raw bytes from ``src`` to ``dst`` without leaving partial files."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    tmp_path = Path(tmp_name)
    try:
        with src.open("rb") as rfh, os.fdopen(fd, "wb") as wfh:
            while True:
                chunk = rfh.read(chunk_size)
                if not chunk:
                    break
                wfh.write(chunk)
            wfh.flush()
            os.fsync(wfh.fileno())
        try:
            os.link(tmp_path, dst)
        except FileExistsError as exc:
            raise FileExistsError(f"Refusing to overwrite existing input copy: {dst}") from exc
        except OSError as exc:
            if exc.errno in (errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV):
                raise IntegrityError(
                    f"Filesystem does not support atomic no-overwrite link publishing for '{dst}': {exc}"
                ) from exc
            raise
        finally:
            tmp_path.unlink(missing_ok=True)
        _fsync_directory(dst.parent)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _resolve_job_dir(job_id_or_dir: str | Path, jobs_root: str | Path | None = None) -> Path:
    root = Path(jobs_root).expanduser().resolve(strict=False) if jobs_root else DEFAULT_JOBS_ROOT.resolve(strict=False)
    candidate_str = str(job_id_or_dir)
    if "/" not in candidate_str and "\\" not in candidate_str and JOB_ID_RE.fullmatch(candidate_str):
        job_dir = root / candidate_str
    else:
        job_dir = Path(candidate_str).expanduser()
    if job_dir.is_symlink():
        raise UnsafePathError(f"Job directory must not be a symlink: {job_dir}")
    resolved = job_dir.resolve(strict=False)
    if jobs_root is not None:
        assert_within_directory(resolved, root, label="job directory")
    if not resolved.is_dir():
        raise FileNotFoundError(f"Job directory not found: {resolved}")
    return resolved


# --------------------------------------------------------------------------
# Manifest validation
# --------------------------------------------------------------------------
def _validate_iso_tz_timestamp(value: Any, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise JobError(f"Manifest field '{field}' must be a non-empty ISO-8601 timestamp string.")
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        raise JobError(f"Manifest field '{field}' is not a valid ISO-8601 timestamp: {value!r}") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise JobError(f"Manifest field '{field}' must be timezone-aware: {value!r}")


def _validate_identity_metadata(identity: Any, field_label: str) -> None:
    """Validate optional ``identity`` / ``copy_identity`` metadata structure."""
    if not isinstance(identity, dict):
        raise JobError(f"Manifest field '{field_label}' must be a JSON object when present.")
    if "is_symlink" in identity and not isinstance(identity["is_symlink"], bool):
        raise JobError(
            f"Manifest field '{field_label}.is_symlink' must be a boolean, got {identity['is_symlink']!r}."
        )
    if "resolved_path" in identity and not isinstance(identity["resolved_path"], str):
        raise JobError(
            f"Manifest field '{field_label}.resolved_path' must be a string, got {identity['resolved_path']!r}."
        )
    for int_key in ("st_dev", "st_ino", "mtime_ns"):
        if int_key in identity:
            val = identity[int_key]
            if val is not None and (isinstance(val, bool) or not isinstance(val, int)):
                raise JobError(
                    f"Manifest field '{field_label}.{int_key}' must be an integer or null, got {val!r}."
                )


def _validate_input_entry(entry: Any, label: str, job_dir: Path | None = None) -> None:
    if not isinstance(entry, dict):
        raise JobError(f"Manifest input entry '{label}' must be a mapping.")
    for key in REQUIRED_INPUT_KEYS:
        if key not in entry or entry[key] in (None, ""):
            raise JobError(f"Manifest input entry '{label}' is missing required field '{key}'.")
    if not isinstance(entry["size_bytes"], int) or isinstance(entry["size_bytes"], bool) or entry["size_bytes"] < 0:
        raise JobError(f"Manifest input entry '{label}' has invalid size_bytes: {entry['size_bytes']!r}")
    sha = str(entry["sha256"])
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise JobError(f"Manifest input entry '{label}' has invalid SHA-256 digest: {sha!r}")
    jp = Path(str(entry["job_path"]))
    if jp.is_absolute() or ".." in jp.parts:
        raise UnsafePathError(
            f"Manifest input entry '{label}' job_path must be a safe relative path: {entry['job_path']!r}"
        )
    if "identity" in entry:
        _validate_identity_metadata(entry["identity"], f"{label}.identity")
    if "copy_identity" in entry:
        _validate_identity_metadata(entry["copy_identity"], f"{label}.copy_identity")
    if job_dir is not None:
        validate_relative_artifact_path(entry["job_path"], job_dir)


def validate_manifest(manifest: dict[str, Any], job_dir: Path | None = None) -> dict[str, Any]:
    """Validate required fields, timestamps, hashes, and relative internal paths."""
    if not isinstance(manifest, dict):
        raise JobError("Job manifest must be a JSON object.")
    for key in REQUIRED_MANIFEST_KEYS:
        if key not in manifest:
            raise JobError(f"Job manifest is missing required field '{key}'.")
    if manifest["schema_version"] != SCHEMA_VERSION:
        raise JobError(
            f"Unsupported manifest schema_version {manifest['schema_version']!r}; expected {SCHEMA_VERSION!r}."
        )
    validate_job_id(manifest["job_id"])
    if manifest["status"] not in VALID_JOB_STATUSES:
        raise JobError(f"Invalid manifest status {manifest['status']!r}.")
    if manifest["source_integrity"] not in VALID_INTEGRITY_STATES:
        raise JobError(f"Invalid manifest source_integrity {manifest['source_integrity']!r}.")
    _validate_iso_tz_timestamp(manifest["created_at"], "created_at")

    if "last_verified_at" in manifest and manifest["last_verified_at"] is not None:
        _validate_iso_tz_timestamp(manifest["last_verified_at"], "last_verified_at")
    if "integrity_failures" in manifest and not isinstance(manifest["integrity_failures"], list):
        raise JobError("Manifest field 'integrity_failures' must be a list.")

    inputs = manifest["inputs"]
    if not isinstance(inputs, dict) or "drawing" not in inputs or "documents" not in inputs:
        raise JobError("Manifest 'inputs' must contain 'drawing' and 'documents' keys.")
    _validate_input_entry(inputs["drawing"], "inputs.drawing", job_dir=job_dir)
    docs = inputs["documents"]
    if not isinstance(docs, list):
        raise JobError("Manifest 'inputs.documents' must be a list.")
    for idx, doc_entry in enumerate(docs):
        _validate_input_entry(doc_entry, f"inputs.documents[{idx}]", job_dir=job_dir)
    return manifest


# --------------------------------------------------------------------------
# Job lifecycle API
# --------------------------------------------------------------------------
def initialize_job(
    drawing_path: str | Path,
    document_paths: Sequence[str | Path] = (),
    job_id: str | None = None,
    jobs_root: str | Path | None = None,
    member: str | None = None,
    allowed_input_root: str | Path | None = None,
) -> dict[str, Any]:
    """Create an isolated job workspace, copy inputs safely, and write job_manifest.json.

    Symlink inputs are rejected by default unless ``allowed_input_root`` is
    explicitly supplied and the symlink resolves inside it. Original input
    files are never modified. On any failure, any partially created job
    workspace is cleaned up automatically.
    """
    drawing_src = validate_existing_file(
        drawing_path,
        allowed_extensions=SUPPORTED_DRAWING_EXTENSIONS,
        allowed_root=allowed_input_root,
    )
    doc_sources: list[Path] = []
    seen_doc_names: set[str] = set()
    for raw_doc in document_paths:
        doc_src = validate_existing_file(
            raw_doc,
            allowed_extensions=SUPPORTED_DOCUMENT_EXTENSIONS,
            allowed_root=allowed_input_root,
        )
        key = doc_src.name.lower()
        if key in seen_doc_names:
            raise JobError(
                f"Duplicate document filename '{doc_src.name}' supplied for the same job."
            )
        seen_doc_names.add(key)
        doc_sources.append(doc_src)

    jid = validate_job_id(job_id) if job_id is not None else generate_job_id(drawing_src, member=member)
    root = Path(jobs_root).expanduser().resolve(strict=False) if jobs_root else DEFAULT_JOBS_ROOT.resolve(strict=False)
    root.mkdir(parents=True, exist_ok=True)
    job_dir = root / jid
    if job_dir.exists() or job_dir.is_symlink():
        raise FileExistsError(f"Job ID '{jid}' already exists at '{job_dir}'.")

    drawing_pre_hash = sha256_file(drawing_src)
    drawing_size = drawing_src.stat().st_size
    doc_pre: list[tuple[Path, str, int]] = [
        (p, sha256_file(p), p.stat().st_size) for p in doc_sources
    ]

    created_dir = False
    try:
        job_dir.mkdir(parents=False, exist_ok=False)
        created_dir = True
        for sub in JOB_SUBDIRS:
            (job_dir / sub).mkdir(parents=True, exist_ok=True)

        drawing_dst = job_dir / "input" / drawing_src.name
        drawing_identity_orig = capture_file_identity(drawing_path)
        _copy_regular_file_stream(drawing_src, drawing_dst)
        drawing_identity_copy = capture_file_identity(drawing_dst)
        copied_check = verify_file_snapshot(
            drawing_dst, drawing_pre_hash, drawing_size, expected_identity=drawing_identity_copy
        )
        if not copied_check["ok"]:
            raise JobError(f"Drawing copy verification failed: {copied_check['error']}")
        orig_check = verify_file_snapshot(
            drawing_path, drawing_pre_hash, drawing_size, expected_identity=drawing_identity_orig
        )
        if not orig_check["ok"]:
            raise JobError(f"CRITICAL: Original drawing changed during initialization: {orig_check['error']}")

        drawing_entry = {
            "original_path": str(drawing_src),
            "job_path": drawing_dst.relative_to(job_dir).as_posix(),
            "file_type": drawing_src.suffix.lower().lstrip("."),
            "size_bytes": drawing_size,
            "sha256": drawing_pre_hash,
            "identity": drawing_identity_orig,
            "copy_identity": drawing_identity_copy,
        }

        doc_entries: list[dict[str, Any]] = []
        for idx, (doc_src, pre_hash, doc_size) in enumerate(doc_pre):
            raw_doc_path = document_paths[idx]
            doc_identity_orig = capture_file_identity(raw_doc_path)
            doc_dst = job_dir / "input" / "documents" / doc_src.name
            _copy_regular_file_stream(doc_src, doc_dst)
            doc_identity_copy = capture_file_identity(doc_dst)
            d_copy_check = verify_file_snapshot(
                doc_dst, pre_hash, doc_size, expected_identity=doc_identity_copy
            )
            if not d_copy_check["ok"]:
                raise JobError(f"Document copy verification failed: {d_copy_check['error']}")
            d_orig_check = verify_file_snapshot(
                raw_doc_path, pre_hash, doc_size, expected_identity=doc_identity_orig
            )
            if not d_orig_check["ok"]:
                raise JobError(f"CRITICAL: Original document changed during initialization: {d_orig_check['error']}")
            doc_entries.append({
                "original_path": str(doc_src),
                "job_path": doc_dst.relative_to(job_dir).as_posix(),
                "file_type": doc_src.suffix.lower().lstrip("."),
                "size_bytes": doc_size,
                "sha256": pre_hash,
                "identity": doc_identity_orig,
                "copy_identity": doc_identity_copy,
            })

        now = _utc_now_iso()
        manifest: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "job_id": jid,
            "status": "INITIALIZED",
            "created_at": now,
            "last_verified_at": now,
            "inputs": {
                "drawing": drawing_entry,
                "documents": doc_entries,
            },
            "source_integrity": "VERIFIED",
            "integrity_failures": [],
        }
        validate_manifest(manifest, job_dir=job_dir)
        manifest_path = job_dir / MANIFEST_REL_PATH
        atomic_write_json(manifest_path, manifest, allow_overwrite=False)
        return {
            "ok": True,
            "job_id": jid,
            "job_dir": str(job_dir),
            "manifest_path": MANIFEST_REL_PATH,
            "manifest": manifest,
        }
    except Exception:
        if created_dir and job_dir.exists():
            shutil.rmtree(job_dir, ignore_errors=True)
        raise


def load_job_manifest(
    job_id_or_dir: str | Path,
    jobs_root: str | Path | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Load and validate ``artifacts/job_manifest.json`` for an existing job."""
    job_dir = _resolve_job_dir(job_id_or_dir, jobs_root=jobs_root)
    manifest, _digest = _read_manifest_with_digest(job_dir)
    return job_dir, manifest


def inspect_job(
    job_id_or_dir: str | Path,
    jobs_root: str | Path | None = None,
) -> dict[str, Any]:
    """Return validated manifest metadata and workspace layout status."""
    job_dir, manifest = load_job_manifest(job_id_or_dir, jobs_root=jobs_root)
    present_dirs = {sub: (job_dir / sub).is_dir() for sub in JOB_SUBDIRS}
    return {
        "ok": True,
        "job_id": manifest["job_id"],
        "job_dir": str(job_dir),
        "manifest_path": MANIFEST_REL_PATH,
        "status": manifest["status"],
        "created_at": manifest["created_at"],
        "last_verified_at": manifest.get("last_verified_at"),
        "source_integrity": manifest["source_integrity"],
        "integrity_failures": manifest.get("integrity_failures", []),
        "drawing": manifest["inputs"]["drawing"],
        "documents": manifest["inputs"]["documents"],
        "directories": present_dirs,
    }


def _iter_manifest_inputs(manifest: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    entries = [("drawing", manifest["inputs"]["drawing"])]
    for i, doc in enumerate(manifest["inputs"]["documents"]):
        entries.append((f"documents[{i}]", doc))
    return entries


def update_job_manifest(
    job_id_or_dir: str | Path,
    updater: Callable[[dict[str, Any]], dict[str, Any]],
    jobs_root: str | Path | None = None,
    timeout_seconds: float = DEFAULT_LOCK_TIMEOUT_SECONDS,
    expected_manifest_sha256: str | None = None,
) -> dict[str, Any]:
    """Perform a locked, validated, atomic read-modify-write on ``job_manifest.json``.

    Re-reads the latest manifest *inside* the lock so concurrent updates never
    silently overwrite unrelated fields or lost updates. Optional
    ``expected_manifest_sha256`` enables optimistic conflict detection.
    """
    job_dir = _resolve_job_dir(job_id_or_dir, jobs_root=jobs_root)
    with manifest_lock(job_dir, timeout_seconds=timeout_seconds):
        current, current_sha = _read_manifest_with_digest(job_dir)
        if expected_manifest_sha256 is not None and current_sha != expected_manifest_sha256.lower():
            raise ManifestConflictError(
                f"Manifest changed concurrently before update: expected sha256 "
                f"{expected_manifest_sha256.lower()}, found {current_sha}."
            )
        updated = updater(dict(current))
        validate_manifest(updated, job_dir=job_dir)
        manifest_path = validate_relative_artifact_path(MANIFEST_REL_PATH, job_dir)
        atomic_write_json(manifest_path, updated, allow_overwrite=True)
        return updated


def _persist_integrity_result(
    job_dir: Path,
    manifest: dict[str, Any],
    ok: bool,
    verified_at: str,
    failures: list[dict[str, Any]],
    timeout_seconds: float = DEFAULT_LOCK_TIMEOUT_SECONDS,
    expected_manifest_sha256: str | None = None,
) -> dict[str, Any]:
    """Atomically update verification status under lock without erasing unrelated fields."""
    def _apply(current: dict[str, Any]) -> dict[str, Any]:
        current["last_verified_at"] = verified_at
        if ok:
            current["source_integrity"] = "VERIFIED"
            current["integrity_failures"] = []
            if current.get("status") == "INTEGRITY_FAILED":
                current["status"] = "INITIALIZED"
        else:
            current["source_integrity"] = "FAILED"
            current["status"] = "INTEGRITY_FAILED"
            current["integrity_failures"] = failures
        return current

    return update_job_manifest(
        job_dir,
        _apply,
        timeout_seconds=timeout_seconds,
        expected_manifest_sha256=expected_manifest_sha256,
    )


def verify_job_integrity(
    job_id_or_dir: str | Path,
    jobs_root: str | Path | None = None,
    check_originals: bool = True,
    persist_status: bool = True,
    lock_timeout_seconds: float = DEFAULT_LOCK_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Verify SHA-256, byte size, and filesystem identity for job inputs (and originals).

    Snapshot binding (optimistic concurrency):
    - Reads manifest bytes once and records ``snapshot_sha256`` from those exact bytes.
    - Verifies files against that snapshot *without* holding the manifest lock during
      potentially lengthy hashing.
    - When ``persist_status=True``, persists the result ONLY if the manifest digest
      still equals ``snapshot_sha256`` under ``manifest_lock()``. If the manifest
      changed concurrently, raises ``ManifestConflictError`` without overwriting the
      newer manifest or applying a stale ``VERIFIED`` status.
    """
    job_dir = _resolve_job_dir(job_id_or_dir, jobs_root=jobs_root)
    manifest, snapshot_sha256 = _read_manifest_with_digest(job_dir)
    checks: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    errors: list[str] = []

    for label, entry in _iter_manifest_inputs(manifest):
        try:
            copy_path = validate_relative_artifact_path(entry["job_path"], job_dir)
            copy_res = verify_file_snapshot(
                copy_path,
                entry["sha256"],
                entry["size_bytes"],
                expected_identity=entry.get("copy_identity"),
            )
        except Exception as exc:
            copy_res = {
                "ok": False,
                "path": str(job_dir / entry["job_path"]),
                "status": "ERROR",
                "expected_sha256": entry["sha256"],
                "actual_sha256": None,
                "expected_size_bytes": entry["size_bytes"],
                "actual_size_bytes": None,
                "identity_checked": False,
                "actual_identity": None,
                "warnings": [],
                "error": str(exc),
            }
        rec_copy = {"target": f"job_copy:{label}", "job_path": entry["job_path"], **copy_res}
        checks.append(rec_copy)
        if not copy_res["ok"]:
            errors.append(f"job_copy:{label}: {copy_res['error']}")
            failures.append({
                "target": f"job_copy:{label}",
                "job_path": entry["job_path"],
                "status": copy_res["status"],
                "expected_sha256": copy_res["expected_sha256"],
                "actual_sha256": copy_res["actual_sha256"],
                "error": copy_res["error"],
            })

        if check_originals:
            orig_res = verify_file_snapshot(
                entry["original_path"],
                entry["sha256"],
                entry["size_bytes"],
                expected_identity=entry.get("identity"),
            )
            rec_orig = {"target": f"original:{label}", "job_path": entry["job_path"], **orig_res}
            checks.append(rec_orig)
            if not orig_res["ok"]:
                errors.append(f"original:{label}: {orig_res['error']}")
                failures.append({
                    "target": f"original:{label}",
                    "job_path": entry["job_path"],
                    "status": orig_res["status"],
                    "expected_sha256": orig_res["expected_sha256"],
                    "actual_sha256": orig_res["actual_sha256"],
                    "error": orig_res["error"],
                })

    ok = len(errors) == 0
    verified_at = _utc_now_iso()
    manifest_updated = False
    if persist_status:
        _persist_integrity_result(
            job_dir,
            manifest,
            ok,
            verified_at,
            failures,
            timeout_seconds=lock_timeout_seconds,
            expected_manifest_sha256=snapshot_sha256,
        )
        manifest_updated = True

    return {
        "ok": ok,
        "job_id": manifest["job_id"],
        "job_dir": str(job_dir),
        "manifest_snapshot_sha256": snapshot_sha256,
        "last_verified_at": verified_at,
        "manifest_updated": manifest_updated,
        "source_integrity": "VERIFIED" if ok else "FAILED",
        "checks": checks,
        "integrity_failures": failures,
        "errors": errors,
    }


def require_job_integrity(
    job_id_or_dir: str | Path,
    jobs_root: str | Path | None = None,
    check_originals: bool = True,
    persist_status: bool = True,
) -> dict[str, Any]:
    """Reusable blocking pre-stage guard: raise ``HashMismatchError`` on any failure."""
    report = verify_job_integrity(
        job_id_or_dir,
        jobs_root=jobs_root,
        check_originals=check_originals,
        persist_status=persist_status,
    )
    if not report["ok"]:
        raise HashMismatchError(
            f"Job '{report['job_id']}' blocked due to source integrity failure: "
            + "; ".join(report["errors"]),
            report=report,
        )
    return report


def _protected_paths_for_job(job_dir: Path, manifest: dict[str, Any]) -> tuple[list[Path], list[Path]]:
    protected_files: list[Path] = []
    for _label, entry in _iter_manifest_inputs(manifest):
        protected_files.append(Path(entry["original_path"]))
        protected_files.append(validate_relative_artifact_path(entry["job_path"], job_dir))
    protected_dirs = [job_dir / "input", job_dir / "artifacts"]
    return protected_files, protected_dirs


def validate_job_output_path(
    job_id_or_dir: str | Path,
    output_path: str | Path,
    jobs_root: str | Path | None = None,
    allowed_extensions: Sequence[str] | None = SUPPORTED_DRAWING_EXTENSIONS,
    allow_existing: bool = False,
) -> dict[str, Any]:
    """Validate a proposed output path against a job's protected inputs and output dir."""
    job_dir, manifest = load_job_manifest(job_id_or_dir, jobs_root=jobs_root)
    protected_files, protected_dirs = _protected_paths_for_job(job_dir, manifest)
    safe = validate_output_path(
        output_path,
        job_dir=job_dir,
        protected_paths=protected_files,
        protected_dirs=protected_dirs,
        allowed_extensions=allowed_extensions,
        allow_existing=allow_existing,
    )
    return {
        "ok": True,
        "job_id": manifest["job_id"],
        "job_dir": str(job_dir),
        "candidate": str(output_path),
        "resolved_output_path": str(safe),
        "relative_output_path": safe.relative_to(job_dir).as_posix(),
    }


def write_job_output_bytes(
    job_id_or_dir: str | Path,
    output_path: str | Path,
    data: bytes,
    jobs_root: str | Path | None = None,
    allowed_extensions: Sequence[str] | None = SUPPORTED_DRAWING_EXTENSIONS,
    allow_existing: bool = False,
    check_originals: bool = True,
) -> dict[str, Any]:
    """Enforce source integrity and atomically write output bytes inside ``output/``."""
    require_job_integrity(job_id_or_dir, jobs_root=jobs_root, check_originals=check_originals)
    job_dir, manifest = load_job_manifest(job_id_or_dir, jobs_root=jobs_root)
    protected_files, protected_dirs = _protected_paths_for_job(job_dir, manifest)
    dest = write_safe_output_bytes(
        output_path,
        data,
        job_dir=job_dir,
        protected_paths=protected_files,
        protected_dirs=protected_dirs,
        allowed_extensions=allowed_extensions,
        allow_existing=allow_existing,
    )
    return {
        "ok": True,
        "job_id": manifest["job_id"],
        "resolved_output_path": str(dest),
        "relative_output_path": dest.relative_to(job_dir).as_posix(),
        "size_bytes": dest.stat().st_size,
        "sha256": sha256_file(dest),
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Isolated job workspace manager & manifest CLI.")
    sub = ap.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize an isolated job workspace.")
    p_init.add_argument("--drawing", required=True, help="Source DWG/DXF drawing path.")
    p_init.add_argument("--doc", action="append", default=[], help="Source PDF/XLSX/XLS path (repeatable).")
    p_init.add_argument("--job-id", default=None, help="Optional explicit unique job ID.")
    p_init.add_argument("--jobs-root", default=None, help="Override default .tmp/jobs directory.")
    p_init.add_argument("--member", default=None, help="Optional member tag used in auto-generated job ID.")
    p_init.add_argument("--allowed-input-root", default=None, help="Optional boundary limiting input symlinks.")

    p_insp = sub.add_parser("inspect", help="Inspect a job manifest and workspace directories.")
    p_insp.add_argument("job", help="Job ID or path to job directory.")
    p_insp.add_argument("--jobs-root", default=None)

    p_ver = sub.add_parser("verify", help="Verify SHA-256 integrity of job inputs (and originals).")
    p_ver.add_argument("job", help="Job ID or path to job directory.")
    p_ver.add_argument("--jobs-root", default=None)
    p_ver.add_argument("--skip-originals", action="store_true", help="Check job input copies only.")
    p_ver.add_argument("--no-persist", action="store_true", help="Do not update manifest status.")

    p_out = sub.add_parser("validate-output", help="Validate a proposed output path for a job.")
    p_out.add_argument("job", help="Job ID or path to job directory.")
    p_out.add_argument("--output", required=True, help="Proposed output file path.")
    p_out.add_argument("--jobs-root", default=None)
    p_out.add_argument("--allow-ext", default=".dxf,.dwg", help="Comma-separated allowed extensions.")
    p_out.add_argument("--allow-existing", action="store_true")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "init":
            res = initialize_job(
                drawing_path=args.drawing,
                document_paths=args.doc,
                job_id=args.job_id,
                jobs_root=args.jobs_root,
                member=args.member,
                allowed_input_root=args.allowed_input_root,
            )
            print(json.dumps(res, indent=2))
            return 0
        if args.command == "inspect":
            res = inspect_job(args.job, jobs_root=args.jobs_root)
            print(json.dumps(res, indent=2))
            return 0
        if args.command == "verify":
            res = verify_job_integrity(
                args.job,
                jobs_root=args.jobs_root,
                check_originals=not args.skip_originals,
                persist_status=not args.no_persist,
            )
            print(json.dumps(res, indent=2))
            return 0 if res["ok"] else 1
        if args.command == "validate-output":
            exts = (
                [e.strip() for e in args.allow_ext.split(",") if e.strip()]
                if args.allow_ext else None
            )
            res = validate_job_output_path(
                args.job,
                args.output,
                jobs_root=args.jobs_root,
                allowed_extensions=exts,
                allow_existing=args.allow_existing,
            )
            print(json.dumps(res, indent=2))
            return 0
    except ManifestConflictError as exc:
        print(json.dumps({"ok": False, "error_type": "MANIFEST_CONFLICT", "error": str(exc)}, indent=2))
        return 1
    except ManifestLockError as exc:
        print(json.dumps({"ok": False, "error_type": "MANIFEST_LOCK_TIMEOUT", "error": str(exc)}, indent=2))
        return 1
    except HashMismatchError as exc:
        print(json.dumps({"ok": False, "error_type": "HASH_MISMATCH", "error": str(exc), "report": exc.report}, indent=2))
        return 1
    except JobError as exc:
        print(json.dumps({"ok": False, "error_type": "JOB_ERROR", "error": str(exc)}, indent=2))
        return 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error_type": type(exc).__name__, "error": str(exc)}, indent=2))
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
