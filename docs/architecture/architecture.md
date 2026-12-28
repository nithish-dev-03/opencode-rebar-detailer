# System Architecture

**Status:** Architectural baseline (Phase 3 documentation). Python refactoring and new tools are deferred to Phase 4+.

## Purpose

OpenCode Agentic Rebar Detailer coordinates structural reinforcement detailing across supplied DWG/DXF drawings and engineering documents (PDF/Excel). OpenCode orchestrates agents, approvals, and communication; Python performs all deterministic extraction, CAD inspection, conversion, generation, hashing, caching, and verification.

## Logical Architecture

```text
USER (DWG/DXF + PDF/Excel + Instructions)
  |
  v
OPENCODE ORCHESTRATOR (primary agent: orchestrator)
  |-- document (subagent)     -> PDF/Excel extraction + provenance -> artifacts/document_result.json
  |-- cad (subagent)          -> Inspect/convert/recover + approved generation -> artifacts/cad_inspection.json, output/*
  |-- verification (subagent) -> Read-only integrity & diff checks -> reports/verification_report.json
  |
  v
PYTHON EXECUTION LAYER (standalone CLIs, zero LLM SDKs)
  |-- Document processing (pdftotext/pypdf; openpyxl; optional PyMuPDF later)
  |-- CAD inspection & operations (ezdxf, ODA File Converter + Xvfb)
  |-- Verification, hashing, job management & cache (stdlib + ezdxf)
  |
  v
JOB ARTIFACTS (.tmp/jobs/<job_id>/)
  |-- input/source.<ext>          (immutable preserved copy)
  |-- input/documents/            (immutable preserved copies)
  |-- working/                    (isolated conversion/recovery copies)
  |-- artifacts/                  (validated JSON contracts)
  |-- output/                     (separate generated CAD file; never overwrites source)
  |-- reports/                    (repair_report.json, verification_report.json)
  |-- logs/execution.log          (structured execution log)
```

## Core Principles

1. **Python-first determinism:** LLMs coordinate and interpret ambiguities; Python executes all parsing, geometry, conversion, hashing, and file writes.
2. **Model independence:** Zero provider/model hardcoding in committed OpenCode configs or Python tools.
3. **Source immutability:** Original drawings and documents are never overwritten; isolated working copies and separate output files are mandatory.
4. **Explicit human control:** Generation requires structured approval (not a bare boolean); verification checks CAD integrity only and never certifies engineering adequacy.
5. **CLI fallback:** Every stage must remain executable sequentially via Python CLI commands even when subagent delegation is unavailable.
6. **Lean stack:** No LangChain, LangGraph, database, Redis, or separate backend server unless a future requirement justifies it.

## Existing vs. Planned Components

| Layer | Existing on current branch (`06d6ed2`) | Planned (Phase 4+) |
| --- | --- | --- |
| OpenCode instructions | `AGENTS.md`, `opencode.jsonc`, `.opencode/commands/detail-reinforcement.md`, `.opencode/agents/*`, `.opencode/skills/*` | Tune permission globs against live OpenCode CLI |
| Document tools | `extract_inputs.py` (PDF), `resolve_request.py` | Excel extractor (`openpyxl`), provenance refs, cache |
| CAD tools | `convert_dwg.py`, `layer_config.py`, `detail_readiness.py`, `repair_structural_dxf.py`, `update_existing_reinforcement.py` | Non-destructive repair service, split geometry matcher, separate output writer |
| Pipeline & verification | `request_pipeline.py` (monolithic legacy) | Safe sequential CLI orchestration, artifact contract validators, independent verifier CLI |
| Source safety foundation (Stage 1) | `file_integrity.py`, `job_manager.py`, `tests/test_file_integrity.py`, `tests/test_job_manager.py` | Wire guards into `request_pipeline.py` and legacy CAD/conversion/repair scripts |
| Artifact contracts (Stage 2.1) | `schemas/common/*`, `schemas/artifacts/*`, `artifact_contracts.py`, `artifact_io.py`, `tests/test_artifact_contracts.py`, `tests/test_artifact_io.py` | Wire contract validators/IO into agents, extractors, verifier, and pipeline |

## Transitional Implementation Gaps (Pending Later Phase 4 Stages)

**Implemented in Phase 4 — Stage 1 / 1.1 / 1.2 / 1.3 (standalone; not yet wired into legacy pipeline):**
- Job workspace manager (`job_manager.py`) and backward-compatible `job_manifest.json` (`schema_version: "1.0"`) under `.tmp/jobs/<job_id>/` with atomic input copies, validated optional filesystem identity snapshots (`identity`/`copy_identity`), persistent `source_integrity`, `last_verified_at`, and `integrity_failures` updates, single-read manifest snapshot digest binding (`verify_job_integrity()` rejects stale writes with `ManifestConflictError` if the manifest changed before persistence), and concurrent-safe locked read-modify-write (`fcntl.flock`).
- Streaming SHA-256 verification, fail-closed symlink inspection (`os.lstat` errors never swallowed; default rejection without `allowed_root`; loop/dangling detection), directory containment checks, protected-input detection, atomic temp+`fsync`+`os.link`/`os.replace` publishing, TOCTOU-mitigated `write_safe_output_bytes()`, and blocking guard `require_job_integrity()` (`file_integrity.py`, `job_manager.py`).
- Stage 1 / 1.1 / 1.2 automated tests (`tests/test_file_integrity.py`, `tests/test_job_manager.py`).
- **Known limits:** POSIX `os.link()` is required for atomic no-overwrite publishing; `fcntl.flock` provides crash-safe locking on POSIX (`O_CREAT | O_EXCL` fallback outside POSIX can leave stale locks on hard crash); complete race-free protection across arbitrary external writers (ODA / `ezdxf.saveas`) is not achievable purely in portable Python.

**Implemented in Phase 4 — Stage 2.1 (standalone; not yet wired into agents or legacy pipeline):**
- Draft 2020-12 JSON Schemas under `schemas/common/` (`artifact-envelope`, `source-reference`, `issue`) and `schemas/artifacts/` (`document-extraction`, `cad-inspection`, `repair-report`, `verification-report`).
- Stdlib-only strict contract validators and centralized enumerations in `.opencode/tools/artifact_contracts.py` (no silent coercion, timezone-aware ISO-8601 timestamps, `MISSING` cannot carry fabricated values, `INFERRED` never equals `APPROVED`, conflicts require >= 2 `source_references`, `verification_report` enforces `NOT_CERTIFIED_REQUIRES_ENGINEER_REVIEW`).
- Safe JSON artifact reader/writer and CLI (`validate`, `inspect`, `write`) in `.opencode/tools/artifact_io.py`, reusing Stage 1 `file_integrity.py` and `job_manager.py` (validates before writing, confines writes to `.json` files in `artifacts/`, `reports/`, or `logs/`, blocks manifest/input/output/working overwrites and symlinks).
- Unit tests in `tests/test_artifact_contracts.py` and `tests/test_artifact_io.py`.

**Legacy overwrite risks still active (NOT yet refactored):**
- `request_pipeline.py` (`dxf_to_dwg(..., drawing)` line 525, `shutil.copy2(readable, drawing)` line 561).
- `convert_dwg.py` (line 144 copies to `dst` without `output != input` check).
- `repair_structural_dxf.py` (lossy rebuild, hardcoded `doc.units = 4`, no `output != input` guard).
- `update_existing_reinforcement.py` (line 1072 overwrites `drawing_path` directly).

**Still pending (Phase 4 Stage 2.2+):**
- Wiring Stage 2.1 artifact contracts and IO into agents and pipeline orchestration.
- Approval-record validation and invalidation when any bound hash changes.
- PDF page-level provenance (`extract_inputs.py` currently reports total page count only).
- Excel extraction (`openpyxl` is installed, extractor CLI not yet built).
- Independent read-only output verification CLI (`verify_output.py`).
- Non-destructive DXF recovery, geometry matching, and engineering rule separation.
- Safe sequential CLI orchestration replacing legacy overwrite paths.
