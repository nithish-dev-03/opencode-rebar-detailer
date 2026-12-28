# Agent Responsibilities

## Overview

The system uses one `primary` agent and three specialist `subagent` agents. No specialist subagent may spawn further subagents (`subagent: "*"` denied).

| Agent | Mode | Owns | Reads | Writes (via Python only) | Prohibited Operations |
| --- | --- | --- | --- | --- | --- |
| `orchestrator` | `primary` | Request understanding, job setup, parallel dispatch, consolidation, approval gates, final delivery | Artifacts, reports, user messages | `job_manifest.json`, `generation_input.json` (only after explicit approval) | Reading raw DXF/full PDFs into context; inventing specs; editing source CAD files; bypassing approval; claiming success without verification |
| `document` | `subagent` | PDF and Excel extraction, page/sheet/row/cell provenance, missing/conflict flags | `input/documents/*`, cached JSON | `artifacts/document_result.json` | Silently resolving conflicts; guessing missing values; modifying source docs; running CAD generation; spawning agents |
| `cad` | `subagent` | DWG/DXF conversion, non-destructive recovery, layer/block/entity/geometry inspection, approved generation | `input/source.*`, `working/*`, `artifacts/generation_input.json`, `config.md` | `working/*`, `artifacts/cad_inspection.json`, `reports/repair_report.json`, `output/*` | Overwriting source drawings; silently discarding unsupported entities; generating without approved input; inventing engineering rules; spawning agents |
| `verification` | `subagent` | Independent output readability, audit checks, source hash preservation, expected vs. unexpected entity/layer diff, report generation | `input/source.*`, `output/*`, `artifacts/*`, `reports/repair_report.json`, `logs/*` | `reports/verification_report.json` | Modifying source or generated CAD files; suppressing warnings; certifying structural correctness; spawning agents |

## Permission Strategy

OpenCode V2 uses ordered `permissions` rules (`action`, `resource`, `effect`: `allow` | `deny` | `ask`) evaluated **last-match-wins**, defaulting unmatched actions to `ask`.

- Permissions are **outer guardrails**, not a security sandbox.
- Phase 4+ Python CLIs must independently enforce source immutability, path containment inside the job directory, and valid approval records.
- Default policy denies broad `edit`/`write`/`shell` actions and whitelists only narrow read/tool invocations per agent.
- All three subagents deny `subagent` invocation so control always returns to `orchestrator`.
- No agent file specifies a `model` field; model selection remains in user/local configuration.

## Context & Handoff Rule

Subagents never return raw PDF text, full Excel sheets, or DXF entity lists in their replies. They persist full outputs under the job directory and return only a compact JSON envelope with `artifact_path` and a short summary.
