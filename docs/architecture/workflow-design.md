# Workflow Design

## End-to-End Execution Flow

```text
User Input (DWG/DXF + PDF/Excel + Prompt)
  |
  v
[1] Orchestrator: Parse request & initialize job (Sequential)
    - Create unique job dir (.tmp/jobs/<job_id>/)
    - Copy source drawing & documents into input/ (immutable)
    - Record SHA-256 hashes & source units in job_manifest.json
  |
  v
[2] Parallel Inspection (Independent branches)
    |-- [2a] document subagent -> PDF + Excel extraction -> document_result.json
    |-- [2b] cad subagent      -> Convert (if DWG), preflight/recover, inspect
                                  metadata/layers/blocks/geometry -> cad_inspection.json
  |
  v
[3] Orchestrator Consolidation (Sequential)
    - Compare document specs vs. CAD geometry & units
    - Surface missing values, conflicts, ambiguities, recovery warnings
  |
  v
[4] Human Review & Authorization Gate (BLOCKING)
    - User supplies missing inputs and resolves conflicts/ambiguities
    - If build_template=false -> generate manual brief and STOP (no CAD output)
    - If build_template=true  -> obtain structured approval record before Stage 5
  |
  v
[5] CAD Generation (Sequential — authorized only)
    - cad subagent invokes deterministic Python generator
    - Reads frozen generation_input.json from disk (no LLM re-typing)
    - Writes separate drawing to output/<stem>_<member>_detail.<ext>
    - Re-checks source SHA-256 before and after write
  |
  v
[6] Independent Verification (Sequential — read-only)
    - verification subagent checks output readability, audit errors,
      source hash preservation, expected vs. unexpected entity/layer changes,
      unsupported/skipped entities, and artifact completeness
    - Writes reports/verification_report.json
  |
  v
[7] Final Delivery (Sequential)
    - Present CAD integrity status separately from engineering approval status
    - Always note: PRELIMINARY — requires qualified structural engineer review
```

## Conditional Branches & Failure Recovery

- **Manual brief mode (`build_template = false`):** Stops after Stage 3/4, outputs the manual brief, and leaves `output/` empty.
- **Partial parallel failure:** If `document` returns `NEEDS_INPUT` or `CONFLICT` while `cad` returns `COMPLETED`, retain the cached CAD inspection artifact and re-run only the affected stage after user clarification.
- **Recovery required (`PARTIALLY_RECOVERED` / `REPAIRED`):** A successful recovery does **not** automatically mean the drawing is safe. Preserve recovery details, unsupported entities, and warnings, and pause for human review at Stage 4.
- **Bounded retries:** Retry at most twice only for transient/format errors (e.g., malformed model JSON envelope). Deterministic failures (missing file, corrupt DXF, conflicting engineering values) halt immediately and report clearly.
- **Subagent fallback:** If the active model cannot invoke subagents reliably, run the exact same stage sequence through standalone Python CLI commands in a single session, still preserving isolated artifacts and independent verification.
