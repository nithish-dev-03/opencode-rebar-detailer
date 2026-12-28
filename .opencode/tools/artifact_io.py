#!/usr/bin/env python3
"""Safe JSON artifact reader, writer, and minimal CLI (Phase 4 — Stage 2.1).

Reuses Stage 1 ``file_integrity.py`` and ``job_manager.py`` directly (zero
duplicate atomic-write or hashing code).

Safety guarantees:
- Validates artifact envelope, schema version, and type-specific data BEFORE writing.
- Rejects writes outside ``artifacts/``, ``reports/``, or ``logs/`` of the job workspace.
- Never allows overwriting ``job_manifest.json``, ``.job_manifest.lock``, or protected inputs.
- Publishes atomically via ``file_integrity.atomic_write_bytes()`` (no partial files).
- Computes and returns the actual SHA-256 digest of the written/read bytes.
- Never executes artifact content.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Sequence

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from artifact_contracts import (  # noqa: E402
    ArtifactValidationError,
    UnsupportedSchemaVersionError,
    validate_artifact_envelope,
)
from file_integrity import (  # noqa: E402
    IntegrityError,
    ProtectedPathError,
    UnsafePathError,
    atomic_write_bytes,
    is_protected_input_path,
    validate_existing_file,
    validate_relative_artifact_path,
)
from job_manager import (  # noqa: E402
    MANIFEST_LOCK_REL_PATH,
    MANIFEST_REL_PATH,
    _resolve_job_dir,
    load_job_manifest,
)

ALLOWED_ARTIFACT_SUBDIRS = ("artifacts", "reports", "logs")
RESERVED_MANIFEST_FILES = frozenset({
    MANIFEST_REL_PATH,
    MANIFEST_LOCK_REL_PATH,
})


def _resolve_artifact_target(job_dir: Path, relative_output: str | Path) -> Path:
    """Ensure target stays strictly inside artifacts/, reports/, or logs/ of ``job_dir``."""
    resolved = validate_relative_artifact_path(relative_output, job_dir)
    rel_posix = resolved.relative_to(job_dir.resolve(strict=False)).as_posix()

    if rel_posix in RESERVED_MANIFEST_FILES or Path(rel_posix).name in {"job_manifest.json", ".job_manifest.lock"}:
        raise ProtectedPathError(
            f"Refusing to overwrite reserved job manifest file: '{rel_posix}'."
        )

    parts = Path(rel_posix).parts
    if len(parts) < 2 or parts[0] not in ALLOWED_ARTIFACT_SUBDIRS:
        raise UnsafePathError(
            f"Artifact destination '{relative_output}' must be a file inside one of "
            f"{list(ALLOWED_ARTIFACT_SUBDIRS)}/ under the job directory."
        )
    if resolved.suffix.lower() != ".json":
        raise IntegrityError(f"Artifact destination must have a .json extension: '{rel_posix}'.")

    # Collect protected input paths (always input/; plus manifest originals if present)
    protected_files: list[Path] = []
    protected_dirs: list[Path] = [job_dir / "input", job_dir / "output", job_dir / "working"]
    manifest_path = job_dir / MANIFEST_REL_PATH
    if manifest_path.is_file():
        _, manifest = load_job_manifest(job_dir)
        protected_files.append(Path(manifest["inputs"]["drawing"]["original_path"]))
        for doc in manifest["inputs"]["documents"]:
            protected_files.append(Path(doc["original_path"]))

    is_prot, reason = is_protected_input_path(resolved, protected_files, protected_dirs)
    if is_prot:
        raise ProtectedPathError(f"Artifact destination '{relative_output}' is protected: {reason}")
    return resolved


def write_artifact(
    artifact: dict[str, Any],
    job_id_or_dir: str | Path,
    relative_output: str | Path,
    *,
    jobs_root: str | Path | None = None,
    expected_job_id: str | None = None,
    allow_existing: bool = False,
) -> dict[str, Any]:
    """Validate and atomically write a JSON artifact inside a job workspace."""
    job_dir = _resolve_job_dir(job_id_or_dir, jobs_root=jobs_root)
    if expected_job_id is None and (job_dir / MANIFEST_REL_PATH).is_file():
        _, manifest = load_job_manifest(job_dir)
        expected_job_id = manifest["job_id"]

    # Validate BEFORE touching the filesystem
    validate_artifact_envelope(artifact, expected_job_id=expected_job_id)

    dest = _resolve_artifact_target(job_dir, relative_output)
    encoded = (json.dumps(artifact, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    actual_sha256 = hashlib.sha256(encoded).hexdigest()

    atomic_write_bytes(dest, encoded, allow_overwrite=allow_existing)
    return {
        "ok": True,
        "job_id": artifact["job_id"],
        "artifact_type": artifact["artifact_type"],
        "artifact_id": artifact["artifact_id"],
        "status": artifact["status"],
        "path": str(dest),
        "relative_path": dest.relative_to(job_dir.resolve(strict=False)).as_posix(),
        "size_bytes": len(encoded),
        "sha256": actual_sha256,
    }


def read_artifact(
    path: str | Path,
    *,
    expected_job_id: str | None = None,
    expected_artifact_type: str | None = None,
    job_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Read and strictly validate a JSON artifact without modifying it."""
    resolved = validate_existing_file(
        path,
        allowed_extensions=(".json",),
        allowed_root=job_dir,
    )
    raw = resolved.read_bytes()
    actual_sha256 = hashlib.sha256(raw).hexdigest()
    try:
        artifact = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ArtifactValidationError(f"Invalid JSON in artifact '{resolved}': {exc}") from exc

    validate_artifact_envelope(
        artifact,
        expected_job_id=expected_job_id,
        expected_artifact_type=expected_artifact_type,
    )
    return {
        "ok": True,
        "path": str(resolved),
        "size_bytes": len(raw),
        "sha256": actual_sha256,
        "artifact": artifact,
    }


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Validate, inspect, and safely write JSON artifacts.")
    sub = ap.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate an existing artifact JSON file.")
    p_val.add_argument("path")
    p_val.add_argument("--job-id", default=None)
    p_val.add_argument("--type", dest="artifact_type", default=None)
    p_val.add_argument("--job-dir", default=None)

    p_insp = sub.add_parser("inspect", help="Read and display validated artifact metadata.")
    p_insp.add_argument("path")
    p_insp.add_argument("--job-id", default=None)
    p_insp.add_argument("--type", dest="artifact_type", default=None)
    p_insp.add_argument("--job-dir", default=None)

    p_wr = sub.add_parser("write", help="Validate and atomically write an artifact into a job workspace.")
    p_wr.add_argument("--input", required=True, help="Source JSON file containing artifact payload.")
    p_wr.add_argument("--job", required=True, help="Job ID or path to job directory.")
    p_wr.add_argument("--output", required=True, help="Relative destination (e.g. artifacts/document_result.json).")
    p_wr.add_argument("--jobs-root", default=None)
    p_wr.add_argument("--allow-existing", action="store_true")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "validate":
            res = read_artifact(
                args.path,
                expected_job_id=args.job_id,
                expected_artifact_type=args.artifact_type,
                job_dir=args.job_dir,
            )
            art = res["artifact"]
            print(json.dumps({
                "ok": True,
                "path": res["path"],
                "sha256": res["sha256"],
                "schema_version": art["schema_version"],
                "artifact_type": art["artifact_type"],
                "job_id": art["job_id"],
                "status": art["status"],
            }, indent=2))
            return 0
        if args.command == "inspect":
            res = read_artifact(
                args.path,
                expected_job_id=args.job_id,
                expected_artifact_type=args.artifact_type,
                job_dir=args.job_dir,
            )
            art = res["artifact"]
            print(json.dumps({
                "ok": True,
                "path": res["path"],
                "size_bytes": res["size_bytes"],
                "sha256": res["sha256"],
                "schema_version": art["schema_version"],
                "artifact_type": art["artifact_type"],
                "artifact_id": art["artifact_id"],
                "job_id": art["job_id"],
                "agent": art["agent"],
                "stage": art["stage"],
                "status": art["status"],
                "created_at": art["created_at"],
                "summary": art["summary"],
                "issue_count": len(art["issues"]),
                "source_reference_count": len(art["source_references"]),
                "requires_human_review": art["requires_human_review"],
            }, indent=2))
            return 0
        if args.command == "write":
            src = validate_existing_file(args.input, allowed_extensions=(".json",))
            try:
                payload = json.loads(src.read_bytes().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ArtifactValidationError(f"Invalid JSON input '{src}': {exc}") from exc
            res = write_artifact(
                payload,
                args.job,
                args.output,
                jobs_root=args.jobs_root,
                allow_existing=args.allow_existing,
            )
            print(json.dumps(res, indent=2))
            return 0
    except UnsupportedSchemaVersionError as exc:
        print(json.dumps({"ok": False, "error_type": "UNSUPPORTED_SCHEMA_VERSION", "error": str(exc)}, indent=2))
        return 1
    except ArtifactValidationError as exc:
        print(json.dumps({
            "ok": False,
            "error_type": "ARTIFACT_VALIDATION_ERROR",
            "error": str(exc),
            "errors": exc.errors,
        }, indent=2))
        return 1
    except Exception as exc:
        print(json.dumps({"ok": False, "error_type": type(exc).__name__, "error": str(exc)}, indent=2))
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
