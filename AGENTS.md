# AutoCAD Rebar Detailing — Project Instructions

AI-assisted orchestration (OpenCode) over deterministic Python tools for structural reinforcement detailing from DWG/DXF drawings and engineering documents (PDF/Excel).

## Core Principles
- **Python-first determinism:** OpenCode coordinates tasks and resolves ambiguities; Python performs all file extraction, CAD inspection, conversion, generation, hashing, and verification.
- **Model independence:** Never hardcode a specific LLM provider/model or add LLM SDK calls to Python tools.
- **Source immutability:** Never overwrite source DWG/DXF drawings or source PDF/Excel documents. Always use isolated working copies and separate output files under `.tmp/jobs/<job_id>/` (or current `.tmp/requests/<work-dir>/` until Phase 4 migration).
- **Engineering safety:** Never invent dimensions, cover, spacing, top bars, levels, BBS marks, or structural rules. Execute only explicitly supplied and approved engineering rules. Preserve actual source units on every numeric value.
- **Verification != certification:** CAD integrity checks never certify structural adequacy; outputs remain `PRELIMINARY` pending qualified structural engineer review.

## Configuration & Layer Standard
- Read `config.md` at project root for the CAD layer mapping and `build_template` mode flag (`false` = manual drawing brief only; `true` = build only after readiness, conflict checks, and explicit approval).
- Stop immediately if `config.md` is missing or invalid.

## Agents & Communication
- Primary agent: `orchestrator`. Subagents: `document`, `cad`, `verification` (none may spawn further subagents).
- Keep full extracted text, spreadsheets, and DXF entity lists on disk; pass compact JSON envelopes (`schema_version`, `job_id`, `agent`, `stage`, `status`, `artifact_path`, `summary`, `issues`, `requires_human_review`) between agents.
- Every workflow must remain sequentially runnable through standalone Python CLI commands when subagent delegation is unavailable.

## Workflow & References
- Canonical user command: `/detail-reinforcement` (`.opencode/commands/detail-reinforcement.md`).
- On-demand procedures live in `.opencode/skills/`.
- Architecture, contracts, safety gates, and model compatibility rules live in `docs/architecture/`.
- Do not modify `main` or `develop`. Scratch artifacts belong under `.tmp/`. Verify behavior with tests before claiming completion.
