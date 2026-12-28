#!/usr/bin/env python3
"""Source-safety and file-integrity primitives (Phase 4 — Stage 1.1 hardened).

Provides streaming SHA-256 hashing, symlink-aware path validation, directory
containment checks, protected-input detection, output-path validation with
TOCTOU mitigation, and atomic file/JSON writes using the Python standard library.

NOTE (limitations):
- Legacy scripts (``request_pipeline.py``, ``convert_dwg.py``,
  ``repair_structural_dxf.py``, ``update_existing_reinforcement.py``) are NOT
  yet wired to these guards and still carry overwrite/lossy-recovery risks.
- Complete kernel-level race-free protection across arbitrary external writers
  (e.g. ODA File Converter or ``ezdxf.saveas(path)``) is not achievable purely
  in portable Python. ``write_safe_output_bytes()`` narrows the TOCTOU window
  using temp+fsync+dir-fd/inode checks and atomic ``os.link``/``os.replace``.
- Atomic no-overwrite creation relies on POSIX ``os.link()`` (hardlinks); on
  filesystems/platforms that do not support hardlinks, it fails explicitly
  rather than falling back to non-atomic exclusive writes.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Sequence

DEFAULT_CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming buffer
SUPPORTED_DRAWING_EXTENSIONS = (".dwg", ".dxf")
SUPPORTED_DOCUMENT_EXTENSIONS = (".pdf", ".xlsx", ".xls")


class IntegrityError(ValueError):
    """Base error for source safety and path/hash integrity violations."""


class UnsafePathError(IntegrityError):
    """Raised when a path escapes permitted boundaries or uses unsafe symlinks."""


class ProtectedPathError(IntegrityError):
    """Raised when an operation targets a protected source or job input file."""


class HashMismatchError(IntegrityError):
    """Raised when a file's SHA-256 hash or byte size fails verification."""

    def __init__(self, message: str, report: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.report = report


# --------------------------------------------------------------------------
# Hashing
# --------------------------------------------------------------------------
def sha256_file(path: str | Path, chunk_size: int = DEFAULT_CHUNK_SIZE) -> str:
    """Compute the SHA-256 hex digest of ``path`` using bounded-memory streaming."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be a positive integer.")
    p = Path(path)
    try:
        st = p.stat()
    except FileNotFoundError:
        raise FileNotFoundError(f"File not found for hashing: {p}") from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise UnsafePathError(f"Symlink loop detected while hashing: {p}") from exc
        raise
    if not stat.S_ISREG(st.st_mode):
        raise IntegrityError(f"Expected a regular file for hashing, got: {p}")
    digest = hashlib.sha256()
    with p.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


# --------------------------------------------------------------------------
# Path, symlink & containment validation
# --------------------------------------------------------------------------
def _check_no_null_bytes(raw: str | Path) -> str:
    text = os.fspath(raw)
    if "\x00" in text:
        raise UnsafePathError("Path contains null byte.")
    if not text.strip():
        raise UnsafePathError("Path must not be empty.")
    return text


def _has_parent_traversal(raw: str | Path) -> bool:
    return ".." in Path(os.fspath(raw)).parts


def _safe_resolve(path: Path, strict: bool = False) -> Path:
    """Resolve ``path`` while translating symlink loops into ``UnsafePathError``."""
    try:
        return path.expanduser().resolve(strict=strict)
    except RuntimeError as exc:
        raise UnsafePathError(f"Symlink loop detected for path '{path}': {exc}") from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise UnsafePathError(f"Symlink loop detected for path '{path}': {exc}") from exc
        raise


def is_within_directory(path: str | Path, directory: str | Path) -> bool:
    """Return True if resolved ``path`` resides within resolved ``directory``."""
    try:
        resolved_path = _safe_resolve(Path(path), strict=False)
        resolved_dir = _safe_resolve(Path(directory), strict=False)
        return resolved_path.is_relative_to(resolved_dir)
    except Exception:
        return False


# Alias matching review terminology
is_path_within = is_within_directory


def assert_within_directory(
    path: str | Path,
    directory: str | Path,
    label: str = "path",
) -> Path:
    """Resolve ``path`` and verify it stays inside ``directory``."""
    _check_no_null_bytes(path)
    resolved_dir = _safe_resolve(Path(directory), strict=False)
    resolved_path = _safe_resolve(Path(path), strict=False)
    if not resolved_path.is_relative_to(resolved_dir):
        raise UnsafePathError(
            f"Unsafe {label} '{path}' resolves to '{resolved_path}', "
            f"outside permitted directory '{resolved_dir}'."
        )
    return resolved_path


def _check_symlink_components_within(path: Path, allowed_root: Path, reject_any_inside_root: bool = False) -> None:
    """Verify no symlink along ``path`` escapes ``allowed_root`` (or exists inside it).

    Fails closed: any filesystem inspection error other than ``ENOENT`` (a
    not-yet-created path component) raises ``UnsafePathError`` instead of
    silently skipping the check.
    """
    root_resolved = _safe_resolve(allowed_root, strict=False)
    probe = path.expanduser()
    if not probe.is_absolute():
        probe = Path.cwd() / probe

    # Walk ancestor chain including probe itself
    ancestors: list[Path] = []
    cur = probe
    while True:
        ancestors.append(cur)
        if cur.parent == cur:
            break
        cur = cur.parent

    for anc in reversed(ancestors):
        try:
            lst = os.lstat(anc)
        except FileNotFoundError:
            # Component does not exist yet (e.g. new output file or subdir); not a symlink.
            continue
        except OSError as exc:
            if exc.errno == errno.ENOTDIR:
                raise UnsafePathError(f"Non-directory component encountered while inspecting '{anc}': {exc}") from exc
            raise UnsafePathError(
                f"Unable to inspect path component '{anc}' for symlink safety (fail-closed): {exc}"
            ) from exc
        if not stat.S_ISLNK(lst.st_mode):
            continue
        parent_resolved = _safe_resolve(anc.parent, strict=False)
        inside_root = parent_resolved.is_relative_to(root_resolved)
        if inside_root and reject_any_inside_root:
            target = _safe_resolve(anc, strict=False)
            raise UnsafePathError(
                f"Symlink component '{anc}' is forbidden inside '{root_resolved}' (points to '{target}')."
            )
        target = _safe_resolve(anc, strict=False)
        if anc == probe or inside_root:
            if not target.is_relative_to(root_resolved):
                raise UnsafePathError(
                    f"Symlink component '{anc}' points to '{target}', outside permitted root '{root_resolved}'."
                )


def _is_symlink_fail_closed(path: Path) -> bool:
    """Return True if ``path`` is a symlink; fail closed on unexpected OSError."""
    try:
        lst = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise UnsafePathError(
            f"Unable to inspect '{path}' for symlink status (fail-closed): {exc}"
        ) from exc
    return stat.S_ISLNK(lst.st_mode)


def _check_symlink_loop_safe(path: Path) -> None:
    """Detect symlink loops and dangling symlinks on ``path`` (fail closed)."""
    if _is_symlink_fail_closed(path):
        _safe_resolve(path, strict=False)
        try:
            path.stat()
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise UnsafePathError(f"Symlink loop detected for path '{path}'.") from exc
            if exc.errno == errno.ENOENT:
                raise FileNotFoundError(f"Broken (dangling) symlink: {path}") from exc
            raise UnsafePathError(
                f"Unable to inspect symlink target for '{path}' (fail-closed): {exc}"
            ) from exc


def validate_existing_file(
    path: str | Path,
    allowed_extensions: Sequence[str] | None = None,
    reject_symlinks: bool | None = None,
    allowed_root: str | Path | None = None,
) -> Path:
    """Validate an existing regular file with strict symlink and extension checks.

    Symlink policy:
    - When ``reject_symlinks`` is ``None`` (default):
      * If ``allowed_root`` is **not** supplied, symlinks are **rejected** by
        default so inputs cannot silently resolve outside the caller's boundary.
      * If ``allowed_root`` **is** supplied, symlinks are allowed **only** if
        every symlink component and final target resolve inside ``allowed_root``.
    - Explicit ``reject_symlinks=True`` rejects all symlinks even inside root.
    - Explicit ``reject_symlinks=False`` permits symlinks (still rejects loops,
      dangling symlinks, non-regular files, and escapes outside ``allowed_root``
      when provided).
    """
    text = _check_no_null_bytes(path)
    p = Path(text).expanduser()
    effective_reject = (allowed_root is None) if reject_symlinks is None else bool(reject_symlinks)

    # Always detect dangling symlinks and symlink loops clearly
    _check_symlink_loop_safe(p)

    if effective_reject and p.is_symlink():
        raise UnsafePathError(
            f"Symlink input rejected by default policy (no allowed_root specified): {p}"
        )
    if allowed_root is not None:
        _check_symlink_components_within(p, Path(allowed_root))

    try:
        exists = p.exists()
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise UnsafePathError(f"Symlink loop detected: {p}") from exc
        raise
    if not exists:
        if p.is_symlink():
            raise FileNotFoundError(f"Broken (dangling) symlink: {p}")
        raise FileNotFoundError(f"File not found: {p}")

    st = p.stat()
    if not stat.S_ISREG(st.st_mode):
        raise IntegrityError(f"Expected a regular file, got: {p}")
    resolved = _safe_resolve(p, strict=True)
    if allowed_root is not None:
        assert_within_directory(resolved, allowed_root, label="input file")
    if allowed_extensions is not None:
        allowed_norm = {ext.lower() if ext.startswith(".") else f".{ext.lower()}" for ext in allowed_extensions}
        if resolved.suffix.lower() not in allowed_norm:
            raise IntegrityError(
                f"Unsupported file extension '{resolved.suffix or '<none>'}' for '{resolved.name}'. "
                f"Allowed: {sorted(allowed_norm)}."
            )
    return resolved


def validate_relative_artifact_path(rel_path: str | Path, job_dir: str | Path) -> Path:
    """Validate a relative path stored in a job manifest stays inside ``job_dir``."""
    text = _check_no_null_bytes(rel_path)
    rel = Path(text)
    if rel.is_absolute():
        raise UnsafePathError(f"Internal artifact path must be relative, got absolute path: {rel_path}")
    if _has_parent_traversal(rel):
        raise UnsafePathError(f"Directory traversal ('..') is forbidden in artifact path: {rel_path}")
    job_root = _safe_resolve(Path(job_dir), strict=False)
    joined = job_root / rel
    _check_symlink_components_within(joined, job_root, reject_any_inside_root=True)
    return assert_within_directory(joined, job_root, label="artifact path")


# --------------------------------------------------------------------------
# Snapshots & verification
# --------------------------------------------------------------------------
def capture_file_identity(path: str | Path) -> dict[str, Any]:
    """Capture filesystem identity metadata (supplements SHA-256 content checks).

    Uses ``os.lstat`` before following symlinks so symlink substitution can be
    detected. Platforms/filesystems reporting missing or zero ``st_dev``/``st_ino``
    store ``None`` for those fields rather than inventing values.
    """
    p = Path(path).expanduser()
    lst = os.lstat(p)
    is_sym = stat.S_ISLNK(lst.st_mode)
    resolved = _safe_resolve(p, strict=True)
    st = os.stat(resolved)
    dev = int(st.st_dev) if getattr(st, "st_dev", None) else None
    ino = int(st.st_ino) if getattr(st, "st_ino", None) else None
    mtime_ns = int(st.st_mtime_ns) if hasattr(st, "st_mtime_ns") else None
    return {
        "is_symlink": is_sym,
        "resolved_path": str(resolved),
        "st_dev": dev,
        "st_ino": ino,
        "mtime_ns": mtime_ns,
    }


def create_file_snapshot(
    path: str | Path,
    base_dir: str | Path | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    allowed_root: str | Path | None = None,
    reject_symlinks: bool | None = None,
) -> dict[str, Any]:
    """Create a metadata + filesystem identity + SHA-256 snapshot for a regular file."""
    raw_p = Path(path).expanduser()
    p = validate_existing_file(
        path,
        reject_symlinks=reject_symlinks,
        allowed_root=allowed_root,
    )
    digest = sha256_file(p, chunk_size=chunk_size)
    size = p.stat().st_size
    identity = capture_file_identity(raw_p)
    snap: dict[str, Any] = {
        "original_path": str(p),
        "file_type": p.suffix.lower().lstrip("."),
        "size_bytes": size,
        "sha256": digest,
        "is_symlink_input": identity["is_symlink"],
        "identity": identity,
    }
    if base_dir is not None:
        base_resolved = _safe_resolve(Path(base_dir), strict=False)
        snap["job_path"] = p.relative_to(base_resolved).as_posix()
    return snap


def verify_file_snapshot(
    path: str | Path,
    expected_sha256: str,
    expected_size_bytes: int | None = None,
    expected_identity: dict[str, Any] | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> dict[str, Any]:
    """Verify file content (SHA-256 + size) and optional filesystem identity.

    Content integrity always relies on SHA-256. Filesystem identity metadata
    (``is_symlink``, ``resolved_path``, ``st_dev``, ``st_ino``) catches path
    replacement or symlink substitution even when bytes remain identical.
    ``mtime_ns`` drift is reported as a diagnostic warning rather than treated
    as proof of content corruption on its own.
    """
    p = Path(path).expanduser()
    result: dict[str, Any] = {
        "ok": False,
        "path": str(p),
        "status": "ERROR",
        "expected_sha256": str(expected_sha256).lower(),
        "actual_sha256": None,
        "expected_size_bytes": expected_size_bytes,
        "actual_size_bytes": None,
        "identity_checked": bool(expected_identity),
        "actual_identity": None,
        "warnings": [],
        "error": None,
    }
    # Fail closed on symlink inspection / loops
    try:
        actual_is_sym = _is_symlink_fail_closed(p)
        if actual_is_sym:
            _safe_resolve(p, strict=False)
        exists = p.exists()
    except (UnsafePathError, OSError) as exc:
        result["status"] = "ERROR"
        result["error"] = f"Could not inspect file '{p}' (fail-closed): {exc}"
        return result

    if not exists:
        result["status"] = "MISSING"
        result["error"] = (
            f"Broken (dangling) symlink: {p}" if actual_is_sym
            else f"File is missing (deleted or moved): {p}"
        )
        return result

    try:
        st = p.stat()
        if not stat.S_ISREG(st.st_mode):
            result["status"] = "ERROR"
            result["error"] = f"Expected a regular file, got: {p}"
            return result
        actual_size = st.st_size
        result["actual_size_bytes"] = actual_size
        actual_hash = sha256_file(p, chunk_size=chunk_size).lower()
        result["actual_sha256"] = actual_hash
        actual_identity = capture_file_identity(p)
        result["actual_identity"] = actual_identity
    except Exception as exc:
        result["status"] = "ERROR"
        result["error"] = str(exc)
        return result

    # 1. Content verification (always authoritative)
    if actual_hash != result["expected_sha256"]:
        result["status"] = "MODIFIED"
        result["error"] = (
            f"SHA-256 mismatch for '{p}': expected {result['expected_sha256']}, got {actual_hash}."
        )
        return result
    if expected_size_bytes is not None and actual_size != expected_size_bytes:
        result["status"] = "SIZE_MISMATCH"
        result["error"] = (
            f"Size mismatch for '{p}': expected {expected_size_bytes} bytes, got {actual_size} bytes."
        )
        return result

    # 2. Optional filesystem identity verification (detects symlink/inode replacement)
    if expected_identity:
        exp_sym = expected_identity.get("is_symlink")
        if exp_sym is False and actual_identity["is_symlink"]:
            result["status"] = "SYMLINK_SUBSTITUTED"
            result["error"] = (
                f"Source path '{p}' was replaced by a symlink pointing to '{actual_identity['resolved_path']}' "
                "(even though file contents match)."
            )
            return result
        exp_resolved = expected_identity.get("resolved_path")
        if exp_resolved and actual_identity["resolved_path"] != exp_resolved:
            result["status"] = "IDENTITY_CHANGED"
            result["error"] = (
                f"Resolved path changed for '{p}': expected '{exp_resolved}', "
                f"got '{actual_identity['resolved_path']}'."
            )
            return result
        exp_dev = expected_identity.get("st_dev")
        act_dev = actual_identity.get("st_dev")
        exp_ino = expected_identity.get("st_ino")
        act_ino = actual_identity.get("st_ino")
        if (
            exp_dev is not None and act_dev is not None and exp_dev != act_dev
        ) or (
            exp_ino is not None and act_ino is not None and exp_ino != act_ino
        ):
            result["status"] = "IDENTITY_CHANGED"
            result["error"] = (
                f"Filesystem object replaced for '{p}': expected (dev={exp_dev}, ino={exp_ino}), "
                f"got (dev={act_dev}, ino={act_ino}). Content hash matches, but path identity changed."
            )
            return result
        exp_mtime = expected_identity.get("mtime_ns")
        act_mtime = actual_identity.get("mtime_ns")
        if exp_mtime is not None and act_mtime is not None and exp_mtime != act_mtime:
            result["warnings"].append(
                f"Modification time changed for '{p}' (expected mtime_ns={exp_mtime}, got {act_mtime}); "
                "content SHA-256 and inode remain unchanged."
            )

    result["ok"] = True
    result["status"] = "VERIFIED"
    return result


# --------------------------------------------------------------------------
# Protected inputs & output path validation
# --------------------------------------------------------------------------
def is_protected_input_path(
    candidate: str | Path,
    protected_paths: Iterable[str | Path] = (),
    protected_dirs: Iterable[str | Path] = (),
) -> tuple[bool, str | None]:
    """Return ``(True, reason)`` if resolved ``candidate`` matches a protected input."""
    cand_resolved = _safe_resolve(Path(candidate), strict=False)
    for raw in protected_paths:
        if not raw:
            continue
        prot = _safe_resolve(Path(raw), strict=False)
        if cand_resolved == prot:
            return True, f"Matches protected file '{prot}'."
    for raw_dir in protected_dirs:
        if not raw_dir:
            continue
        pdir = _safe_resolve(Path(raw_dir), strict=False)
        if cand_resolved.is_relative_to(pdir):
            return True, f"Resides inside protected directory '{pdir}'."
    return False, None


def validate_output_path(
    candidate: str | Path,
    job_dir: str | Path,
    protected_paths: Iterable[str | Path] = (),
    protected_dirs: Iterable[str | Path] = (),
    allowed_extensions: Sequence[str] | None = None,
    allow_existing: bool = False,
) -> Path:
    """Validate that a proposed output path is strictly safe for writing.

    Enforces:
    - No null bytes or ``..`` traversal components.
    - No symlink at ``job_dir``, ``job_dir/output``, any intermediate directory
      inside ``job_dir/output``, or the target filename itself.
    - Resolved destination resides strictly inside ``job_dir/output`` (not equal
      to ``output/`` itself).
    - Resolved destination never matches any protected input file or directory.
    - Optional extension allowlist and existing-file overwrite prevention.
    """
    text = _check_no_null_bytes(candidate)
    if _has_parent_traversal(text):
        raise UnsafePathError(f"Directory traversal ('..') is forbidden in output path: {candidate}")

    raw_job = Path(job_dir).expanduser()
    if _is_symlink_fail_closed(raw_job):
        raise UnsafePathError(f"Job directory must not be a symlink: {raw_job}")
    job_root = _safe_resolve(raw_job, strict=False)
    raw_output_dir = job_root / "output"
    if _is_symlink_fail_closed(raw_output_dir):
        raise UnsafePathError(f"Job output directory must not be a symlink: {raw_output_dir}")
    output_dir = _safe_resolve(raw_output_dir, strict=False)
    input_dir = _safe_resolve(job_root / "input", strict=False)

    raw_cand = Path(text).expanduser()
    cand_abs = raw_cand if raw_cand.is_absolute() else (output_dir / raw_cand)

    # Check symlink loops & reject ANY symlink at destination or inside output_dir
    if _is_symlink_fail_closed(cand_abs):
        target = _safe_resolve(cand_abs, strict=False)
        all_prot_dirs = [input_dir, *list(protected_dirs)]
        is_prot, reason = is_protected_input_path(target, protected_paths, all_prot_dirs)
        if is_prot:
            raise ProtectedPathError(
                f"Refusing symlink output path '{candidate}' (resolves to protected target '{target}': {reason})."
            )
        raise UnsafePathError(
            f"Refusing symlink output path '{candidate}' (resolves to '{target}')."
        )
    _check_symlink_components_within(cand_abs, job_root, reject_any_inside_root=True)

    resolved = _safe_resolve(cand_abs, strict=False)

    all_protected_dirs = [input_dir, *list(protected_dirs)]
    is_prot, reason = is_protected_input_path(resolved, protected_paths, all_protected_dirs)
    if is_prot:
        raise ProtectedPathError(f"Output path '{candidate}' is protected: {reason}")

    if resolved == output_dir:
        raise UnsafePathError(f"Output path must name a file inside '{output_dir}', not the directory itself.")
    if not resolved.is_relative_to(output_dir):
        raise UnsafePathError(
            f"Output path '{candidate}' resolves to '{resolved}', outside permitted job output directory '{output_dir}'."
        )

    if resolved.exists() and resolved.is_dir():
        raise UnsafePathError(f"Output path points to an existing directory: {resolved}")
    if resolved.exists() and not allow_existing:
        raise IntegrityError(
            f"Refusing to overwrite existing output file '{resolved}' (allow_existing=False)."
        )

    if allowed_extensions is not None:
        allowed_norm = {ext.lower() if ext.startswith(".") else f".{ext.lower()}" for ext in allowed_extensions}
        if resolved.suffix.lower() not in allowed_norm:
            raise IntegrityError(
                f"Unsupported output extension '{resolved.suffix or '<none>'}' for '{resolved.name}'. "
                f"Allowed: {sorted(allowed_norm)}."
            )
    return resolved


# --------------------------------------------------------------------------
# Atomic writes (never leave partial destination on failure)
# --------------------------------------------------------------------------
def _fsync_directory(directory: Path) -> None:
    """Best-effort directory fsync on POSIX so rename/link entries are durable."""
    if not hasattr(os, "O_DIRECTORY"):
        return
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def _dir_identity(directory: Path) -> tuple[int, int]:
    st = os.lstat(directory)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise UnsafePathError(f"Parent path is not a real non-symlink directory: {directory}")
    return (st.st_dev, st.st_ino)


def atomic_write_bytes(
    target: str | Path,
    data: bytes,
    allow_overwrite: bool = True,
    expected_parent_id: tuple[int, int] | None = None,
) -> Path:
    """Atomically write bytes to ``target`` without ever leaving a partial destination.

    - Writes completely to a sibling temp file, flushes, and ``fsync``s it.
    - When ``allow_overwrite=False``, publishes atomically via ``os.link()`` so
      an existing destination raises ``FileExistsError`` and a failed write never
      leaves a partial file at ``target``.
    - When ``allow_overwrite=True``, publishes atomically via ``os.replace()``.
    - Always cleans up the temp file on failure or completion.
    - When ``expected_parent_id`` is supplied, re-verifies the parent directory
      has not been swapped/symlinked right before publishing.
    """
    raw_target = Path(target).expanduser()
    if raw_target.is_symlink():
        raise UnsafePathError(f"Refusing atomic write to symlink destination: {raw_target}")
    dest = _safe_resolve(raw_target, strict=False)
    dest.parent.mkdir(parents=True, exist_ok=True)
    parent_id = _dir_identity(dest.parent)
    if expected_parent_id is not None and parent_id != expected_parent_id:
        raise UnsafePathError(
            f"Destination parent directory changed unexpectedly before publish: {dest.parent}"
        )

    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())

        # Re-check parent directory identity right before atomic publish (TOCTOU mitigation)
        if _dir_identity(dest.parent) != parent_id:
            raise UnsafePathError(
                f"Destination parent directory was replaced during write: {dest.parent}"
            )
        if raw_target.is_symlink():
            raise UnsafePathError(f"Destination became a symlink during write: {raw_target}")

        if allow_overwrite:
            os.replace(tmp_path, dest)
        else:
            try:
                os.link(tmp_path, dest)
            except FileExistsError as exc:
                raise FileExistsError(f"Refusing to overwrite existing file: {dest}") from exc
            except OSError as exc:
                if exc.errno in (errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV):
                    raise IntegrityError(
                        f"Filesystem does not support atomic no-overwrite link publishing for '{dest}': {exc}"
                    ) from exc
                raise
            finally:
                # Always remove staging temp file after link attempt
                tmp_path.unlink(missing_ok=True)
        _fsync_directory(dest.parent)
        return dest
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(
    target: str | Path,
    payload: dict[str, Any],
    allow_overwrite: bool = True,
) -> Path:
    """Atomically write UTF-8 JSON to ``target``."""
    encoded = (json.dumps(payload, indent=2, default=str) + "\n").encode("utf-8")
    return atomic_write_bytes(target, encoded, allow_overwrite=allow_overwrite)


def write_safe_output_bytes(
    candidate: str | Path,
    data: bytes,
    job_dir: str | Path,
    protected_paths: Iterable[str | Path] = (),
    protected_dirs: Iterable[str | Path] = (),
    allowed_extensions: Sequence[str] | None = None,
    allow_existing: bool = False,
) -> Path:
    """Validate and atomically publish output bytes inside ``job_dir/output``.

    Couples validation and publishing closely to narrow the TOCTOU window:
    1. Validates path, symlinks, protected inputs, and extension.
    2. Creates non-existing parent subdirectories inside ``output/``.
    3. Captures parent directory ``(st_dev, st_ino)`` via ``lstat``.
    4. Re-validates path immediately before atomic publish.
    5. Publishes atomically with ``os.link`` (when ``allow_existing=False``) or
       ``os.replace`` (when ``allow_existing=True``).
    """
    dest = validate_output_path(
        candidate,
        job_dir=job_dir,
        protected_paths=protected_paths,
        protected_dirs=protected_dirs,
        allowed_extensions=allowed_extensions,
        allow_existing=allow_existing,
    )
    # Create parent dirs inside output/ carefully (no symlink components)
    dest.parent.mkdir(parents=True, exist_ok=True)
    parent_id = _dir_identity(dest.parent)

    # Re-validate right before write in case filesystem changed during mkdir
    dest_rechecked = validate_output_path(
        dest,
        job_dir=job_dir,
        protected_paths=protected_paths,
        protected_dirs=protected_dirs,
        allowed_extensions=allowed_extensions,
        allow_existing=allow_existing,
    )
    if dest_rechecked != dest:
        raise UnsafePathError(
            f"Output path resolution changed between validation and write: '{dest}' -> '{dest_rechecked}'."
        )
    return atomic_write_bytes(
        dest_rechecked,
        data,
        allow_overwrite=allow_existing,
        expected_parent_id=parent_id,
    )


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Source safety and file-integrity utilities.")
    sub = ap.add_subparsers(dest="command", required=True)

    p_hash = sub.add_parser("hash", help="Compute streaming SHA-256 of a file.")
    p_hash.add_argument("path")

    p_ver = sub.add_parser("verify-hash", help="Verify a file against an expected SHA-256.")
    p_ver.add_argument("path")
    p_ver.add_argument("--expected-sha256", required=True)
    p_ver.add_argument("--expected-size", type=int, default=None)

    p_out = sub.add_parser("validate-output", help="Validate a proposed output path inside a job directory.")
    p_out.add_argument("candidate")
    p_out.add_argument("--job-dir", required=True)
    p_out.add_argument("--protected", action="append", default=[])
    p_out.add_argument("--allow-ext", default=None, help="Comma-separated extensions, e.g. .dxf,.dwg")
    p_out.add_argument("--allow-existing", action="store_true")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "hash":
            resolved = validate_existing_file(args.path)
            print(json.dumps({
                "ok": True,
                "path": str(resolved),
                "size_bytes": resolved.stat().st_size,
                "sha256": sha256_file(resolved),
            }, indent=2))
            return 0
        if args.command == "verify-hash":
            res = verify_file_snapshot(args.path, args.expected_sha256, args.expected_size)
            print(json.dumps(res, indent=2))
            return 0 if res["ok"] else 1
        if args.command == "validate-output":
            exts = (
                [e.strip() for e in args.allow_ext.split(",") if e.strip()]
                if args.allow_ext else None
            )
            safe_path = validate_output_path(
                args.candidate,
                args.job_dir,
                protected_paths=args.protected,
                allowed_extensions=exts,
                allow_existing=args.allow_existing,
            )
            print(json.dumps({"ok": True, "resolved_output_path": str(safe_path)}, indent=2))
            return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
