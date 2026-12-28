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
| Pipeline & verification | `request_pipeline.py` (monolithic) | Job manager, JSON contract validator, independent verifier CLI |

## Transitional Implementation Gaps (Pending Phase 4)

The following capabilities are **designed in Phase 3 documentation only** and are **not yet implemented** in Python:

- Job manager and `job_manifest.json` persistence (`.tmp/jobs/<job_id>/`).
- Structured JSON artifact writer/reader CLIs (`document_result.json`, `cad_inspection.json`, `repair_report.json`, `verification_report.json`).
- Approval-record validation and invalidation when any bound hash changes.
- PDF page-level provenance (`extract_inputs.py` currently reports total page count only).
- Excel extraction (`openpyxl` is installed, extractor CLI not yet built).
- Independent read-only output verification CLI (`verify_output.py`).
- Safe sequential CLI orchestration (legacy `request_pipeline.py` still contains overwrite paths).
- Source immutability (`output != input`) and before/after SHA-256 verification in Python.
