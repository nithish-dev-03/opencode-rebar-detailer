#!/usr/bin/env python3
"""Source-safety and file-integrity primitives (Phase 4 — Stage 1).

Provides streaming SHA-256 hashing, symlink-aware path validation, directory
containment checks, protected-input detection, output-path validation, and
atomic file/JSON writes using Python standard library modules only.

NOTE: Legacy scripts (``request_pipeline.py``, ``convert_dwg.py``,
``repair_structural_dxf.py``, ``update_existing_reinforcement.py``) are NOT
yet wired to these guards. Do not assume legacy scripts are protected until
they are integrated in later stages.
"""
from __future__ import annotations

import argparse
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


# --------------------------------------------------------------------------
# Hashing
# --------------------------------------------------------------------------
def sha256_file(path: str | Path, chunk_size: int = DEFAULT_CHUNK_SIZE) -> str:
    """Compute the SHA-256 hex digest of ``path`` using bounded-memory streaming."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be a positive integer.")
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"File not found for hashing: {p}")
    st = p.stat()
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


def is_within_directory(path: str | Path, directory: str | Path) -> bool:
    """Return True if resolved ``path`` resides within resolved ``directory``."""
    try:
        resolved_path = Path(path).expanduser().resolve(strict=False)
        resolved_dir = Path(directory).expanduser().resolve(strict=False)
        return resolved_path.is_relative_to(resolved_dir)
    except Exception:
        return False


def assert_within_directory(
    path: str | Path,
    directory: str | Path,
    label: str = "path",
) -> Path:
    """Resolve ``path`` and verify it stays inside ``directory``."""
    _check_no_null_bytes(path)
    resolved_dir = Path(directory).expanduser().resolve(strict=False)
    resolved_path = Path(path).expanduser().resolve(strict=False)
    if not resolved_path.is_relative_to(resolved_dir):
        raise UnsafePathError(
            f"Unsafe {label} '{path}' resolves to '{resolved_path}', "
            f"outside permitted directory '{resolved_dir}'."
        )
    return resolved_path


def _check_symlink_components_within(path: Path, allowed_root: Path) -> None:
    """Verify no symlink along ``path`` escapes ``allowed_root``."""
    root_resolved = allowed_root.expanduser().resolve(strict=False)
    # Check path itself if it is a symlink
    if path.is_symlink():
        target_resolved = path.resolve(strict=False)
        if not target_resolved.is_relative_to(root_resolved):
            raise UnsafePathError(
                f"Symlink '{path}' points to '{target_resolved}', outside permitted root '{root_resolved}'."
            )
    # Check existing ancestor components (stops at filesystem root)
    probe = path if path.is_absolute() else (Path.cwd() / path)
    # Walk from top existing parent down toward probe
    ancestors: list[Path] = []
    cur = probe
    while True:
        ancestors.append(cur)
        if cur.parent == cur:
            break
        cur = cur.parent
    for anc in reversed(ancestors):
        if anc.is_symlink():
            target = anc.resolve(strict=False)
            # Only enforce root containment for symlinks inside allowed_root
            # (system symlinks like /var -> /private/var above root are ignored).
            if anc.parent.resolve(strict=False).is_relative_to(root_resolved):
                if not target.is_relative_to(root_resolved):
                    raise UnsafePathError(
                        f"Symlink component '{anc}' points to '{target}', outside permitted root '{root_resolved}'."
                    )


def validate_existing_file(
    path: str | Path,
    allowed_extensions: Sequence[str] | None = None,
    reject_symlinks: bool = False,
    allowed_root: str | Path | None = None,
) -> Path:
    """Validate an existing regular file with optional extension and symlink checks."""
    text = _check_no_null_bytes(path)
    p = Path(text).expanduser()
    if reject_symlinks and p.is_symlink():
        raise UnsafePathError(f"Symlinks are not permitted for input file: {p}")
    if allowed_root is not None:
        _check_symlink_components_within(p, Path(allowed_root))
    if not p.exists():
        if p.is_symlink():
            raise FileNotFoundError(f"Broken symlink: {p}")
        raise FileNotFoundError(f"File not found: {p}")
    st = p.stat()
    if not stat.S_ISREG(st.st_mode):
        raise IntegrityError(f"Expected a regular file, got: {p}")
    resolved = p.resolve(strict=True)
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
    job_root = Path(job_dir).expanduser().resolve(strict=False)
    joined = job_root / rel
    _check_symlink_components_within(joined, job_root)
    return assert_within_directory(joined, job_root, label="artifact path")


# --------------------------------------------------------------------------
# Snapshots & verification
# --------------------------------------------------------------------------
def create_file_snapshot(
    path: str | Path,
    base_dir: str | Path | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> dict[str, Any]:
    """Create a metadata + SHA-256 snapshot for an existing regular file."""
    p = validate_existing_file(path)
    digest = sha256_file(p, chunk_size=chunk_size)
    size = p.stat().st_size
    snap: dict[str, Any] = {
        "original_path": str(p),
        "file_type": p.suffix.lower().lstrip("."),
        "size_bytes": size,
        "sha256": digest,
        "is_symlink_input": Path(path).expanduser().is_symlink(),
    }
    if base_dir is not None:
        base_resolved = Path(base_dir).expanduser().resolve(strict=False)
        snap["job_path"] = p.relative_to(base_resolved).as_posix()
    return snap


def verify_file_snapshot(
    path: str | Path,
    expected_sha256: str,
    expected_size_bytes: int | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> dict[str, Any]:
    """Verify a file still exists with its expected SHA-256 (and optional size)."""
    p = Path(path).expanduser()
    result: dict[str, Any] = {
        "ok": False,
        "path": str(p),
        "status": "ERROR",
        "expected_sha256": str(expected_sha256).lower(),
        "actual_sha256": None,
        "expected_size_bytes": expected_size_bytes,
        "actual_size_bytes": None,
        "error": None,
    }
    if not p.exists():
        result["status"] = "MISSING"
        result["error"] = f"File is missing (deleted or moved): {p}"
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
    except Exception as exc:
        result["status"] = "ERROR"
        result["error"] = str(exc)
        return result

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
    cand_resolved = Path(candidate).expanduser().resolve(strict=False)
    for raw in protected_paths:
        if not raw:
            continue
        prot = Path(raw).expanduser().resolve(strict=False)
        if cand_resolved == prot:
            return True, f"Matches protected file '{prot}'."
    for raw_dir in protected_dirs:
        if not raw_dir:
            continue
        pdir = Path(raw_dir).expanduser().resolve(strict=False)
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
    - No symlinks escaping ``job_dir/output``.
    - Resolved destination resides strictly inside ``job_dir/output`` (not equal
      to ``output/`` itself).
    - Resolved destination never matches any protected input file or directory
      (including symlink aliases pointing at protected inputs).
    - Optional extension allowlist and existing-file overwrite prevention.
    """
    text = _check_no_null_bytes(candidate)
    if _has_parent_traversal(text):
        raise UnsafePathError(f"Directory traversal ('..') is forbidden in output path: {candidate}")

    job_root = Path(job_dir).expanduser().resolve(strict=False)
    output_dir = (job_root / "output").resolve(strict=False)
    input_dir = (job_root / "input").resolve(strict=False)

    # Reject symlinked job/output directories pointing outside job root
    raw_output_dir = job_root / "output"
    if raw_output_dir.is_symlink():
        raise UnsafePathError(f"Job output directory must not be a symlink: {raw_output_dir}")

    raw_cand = Path(text).expanduser()
    cand_abs = raw_cand if raw_cand.is_absolute() else (output_dir / raw_cand)

    # Reject symlink pointing outside output_dir or to protected input
    if cand_abs.is_symlink():
        target = cand_abs.resolve(strict=False)
        raise ProtectedPathError(
            f"Refusing symlink output path '{candidate}' (resolves to '{target}')."
        )
    _check_symlink_components_within(cand_abs, output_dir)

    resolved = cand_abs.resolve(strict=False)

    # Check protected inputs FIRST for clear error semantics
    all_protected_dirs = [input_dir, *list(protected_dirs)]
    is_prot, reason = is_protected_input_path(resolved, protected_paths, all_protected_dirs)
    if is_prot:
        raise ProtectedPathError(f"Output path '{candidate}' is protected: {reason}")

    # Require strictly inside job_dir/output/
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
# Atomic writes
# --------------------------------------------------------------------------
def atomic_write_bytes(
    target: str | Path,
    data: bytes,
    allow_overwrite: bool = True,
) -> Path:
    """Atomically write bytes to ``target`` using temp-file + fsync + replace."""
    dest = Path(target).expanduser().resolve(strict=False)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not allow_overwrite:
        # Exclusive creation guarantees we never overwrite an existing file.
        try:
            with dest.open("xb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
        except FileExistsError as exc:
            raise FileExistsError(f"Refusing to overwrite existing file: {dest}") from exc
        return dest

    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return dest


def atomic_write_json(
    target: str | Path,
    payload: dict[str, Any],
    allow_overwrite: bool = True,
) -> Path:
    """Atomically write UTF-8 JSON to ``target``."""
    encoded = (json.dumps(payload, indent=2, default=str) + "\n").encode("utf-8")
    return atomic_write_bytes(target, encoded, allow_overwrite=allow_overwrite)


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
