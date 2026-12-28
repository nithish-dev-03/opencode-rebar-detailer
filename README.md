# AutoCAD Rebar Automation

Generate standardized footing reinforcement detail **template blocks** (`REBAR_DETAIL_<member>`) from existing AutoCAD `.dwg` or `.dxf` drawings and structural PDF/Excel schedules. Designed to work with **OpenCode** via the `/detail-reinforcement` command and standalone Python tools.

> **Target Workflow (Architecture):** Preserve the original drawing untouched → process an isolated working copy → require explicit human approval → save generated detailing to a **separate output file** → run independent read-only verification.
>
> **Transitional Status (Pending Phase 4):** The agent/command/skill architecture is documented in `docs/architecture/`, but legacy Python scripts (`request_pipeline.py`, `update_existing_reinforcement.py`, `repair_structural_dxf.py`, `convert_dwg.py`) still contain overwrite and lossy-recovery risks. Full Python enforcement is **pending Phase 4** — do not run legacy scripts unattended against irreplaceable source drawings.

> **Engineering Notice:** Generated details are intended to assist CAD drafting and must be reviewed and approved by a qualified structural engineer before construction. Ambiguous or missing schedule data (such as cover or hook assumptions) is explicitly flagged in the JSON report instead of fabricated.

## Proposed Architecture

```text
                        ┌──────────────────────────────┐
                        │             USER             │
                        │ DWG/DXF · PDF/Excel · Prompts│
                        └──────────────┬───────────────┘
                                       │
                                       ▼
         ┌───────────────────────────────────────────────────────────┐
         │                     MAIN ORCHESTRATOR                     │
         │                      [Primary agent]                      │
         │      Plans · Delegates · Coordinates · Handles approvals  │
         └──────────────┬────────────────────────┬───────────────────┘
                        │                        │
        ┌───────────────┴───────┐        ┌───────┴───────┐        ┌───────────────┴───────┐
        │       Document        │        │      CAD      │        │     Verification      │
        │     PDF / Excel       │        │   DWG / DXF   │        │     Output checks     │
        └───────────────┬───────┘        └───────┬───────┘        └───────────────┬───────┘
                        │                        │                        │
                        └────────────────────────┼────────────────────────┘
                                                 ▼
         ┌───────────────────────────────────────────────────────────┐
         │                  SHARED PYTHON TOOL LAYER                 │
         │    Inspection · Extraction · Conversion · Gen · Validation│
         └──────────────────────────────┬────────────────────────────┘
                                       │
                                       ▼
         ┌───────────────────────────────────────────────────────────┐
         │                         JOB OUTPUT                        │
         │       Separate CAD drawing · Verification report · Logs     │
         └───────────────────────────────────────────────────────────┘

```
## Features

- **Workflow switch (`build_template` in `config.md`)** — controls the pre-build stage:
  - `false` (default): do not edit the drawing; produce a detailed junior-engineer manual drawing brief (confirmed dimensions/reinforcement, missing-data flags, layer table, step-by-step plan/section instructions and QA checklist).
  - `true`: run the data-readiness check first, then build/update the embedded template only if every required value is available; otherwise stop without editing and report exactly what is missing.
- **No fabricated defaults** — missing cover, bar spacing, column outline, top reinforcement status, levels or BBS marks are reported as missing instead of invented.
- **Separate-output safety workflow (target architecture):** Original drawings are preserved untouched, processing runs on an isolated working copy, generation requires explicit approval, output is saved to a separate file, and an independent read-only verifier checks integrity. *(Python-side enforcement is pending Phase 4; see Transitional Implementation Gaps below.)*
- **Template-only detail blocks** — builds the requested member's `REBAR_DETAIL_<member>` block definition without pasting an INSERT into modelspace (`added_handles` and `removed_handles` stay empty).
- **Backups & checks** — legacy runs write backups under `.tmp/backups/`, run DXF audit checks, and perform DWG round-trip reloads.
- **Native DWG & DXF support** — converts `.dwg` ↔ `.dxf` automatically via **ODA File Converter** + **Xvfb** (headlessly on Linux). *(Legacy `request_pipeline.py` currently converts back over the source DWG path; separate output enforcement is pending Phase 4.)*
- **PDF schedule extraction** — parses Foundation Schedule data and BBS bar marks (when present) using `pdftotext -layout` with `pypdf` fallback.
- **Enforced CAD layer standard** — reads `config.md` before every edit via `layer_config.py`. Reuses existing mapped layers without modifying their color/linetype (reporting mismatches as warnings) and never creates ad-hoc entity layers like `REBAR_DETAIL_F1`.
- **Template-only output** — saves the grouped detail as an embedded `REBAR_DETAIL_<member>` block definition for manual insertion in AutoCAD; the placement/collision/INSERT functionality is intentionally removed.
- **Clean, prompt-gated output** — defaults to **diagram + real `DIMENSION` entities only** (plan + section). Notes, assumptions, subtitles, and BBS tables are added only when explicitly requested in the prompt.

## Project Structure

```text
.
├── AGENTS.md                               # Project workflow rules for OpenCode
├── config.md                               # Single source of truth for CAD layers & object mapping
├── compose.yaml                            # Docker Compose service (mounts drawings, .tmp/, and ODA)
├── Dockerfile                              # Container image with Python, poppler-utils, Xvfb & Qt/XCB libs
├── .dockerignore                           # Excludes .tmp/, CAD files, and caches from image build
├── opencode.jsonc                          # OpenCode config registering /detail-reinforcement
├── requirements.txt                        # Python dependencies
└── .opencode/
    ├── agents/                             # OpenCode agents (orchestrator, document, cad, verification)
    ├── commands/
    │   └── detail-reinforcement.md         # Canonical slash command for OpenCode
    ├── skills/                             # On-demand reusable skill playbooks
    └── tools/
        ├── artifact_contracts.py           # Stage 2.1: standardized artifact envelope, enums & strict stdlib validators
        ├── artifact_io.py                  # Stage 2.1: safe validated JSON artifact reader/writer & CLI
        ├── file_integrity.py               # Stage 1: streaming SHA-256, symlink/path/output guards & atomic JSON writes
        ├── job_manager.py                  # Stage 1: isolated .tmp/jobs/<job_id>/ workspace & manifest CLI
        ├── request_pipeline.py             # Legacy end-to-end pipeline (NOT yet wired to Stage 1 guards; Phase 4 pending)
        ├── resolve_request.py              # Parses a raw message into PDF path, drawing path, and prompt
        ├── extract_inputs.py               # Extracts text and foundation schedule specs from PDFs
        ├── detail_readiness.py             # Pre-build readiness checks + junior-engineer manual drawing brief
        ├── layer_config.py                 # Loads and enforces layer mappings and workflow settings from config.md
        ├── convert_dwg.py                  # DWG ↔ DXF conversion via ODA File Converter + Xvfb
        ├── repair_structural_dxf.py        # Legacy lossy DXF rebuild (blocked by cad agent permissions; Phase 4 replacement pending)
        └── update_existing_reinforcement.py # Builds template block definition (legacy script overwrites input path; Phase 4 fix pending)
```

Runtime artifacts (`.tmp/backups/`, `.tmp/conversion/`, `.tmp/requests/`) are created automatically under `.tmp/` and excluded via `.gitignore`.

## Prerequisites

### Python packages

- Python 3.10+
- Install dependencies:

```bash
pip install -r requirements.txt
```

This installs:
- `ezdxf>=1.3.0`
- `pypdf>=4.0.0`

### System tools (recommended / required for DWG)

- **`pdftotext` / `pdfinfo`** (`poppler-utils`) — preferred for layout-preserving PDF schedule extraction (`pypdf` is used as a fallback if unavailable).
- **ODA File Converter + Xvfb** — required for `.dwg` input/output on Linux. The converter is discovered automatically from:
  1. `ODA_FILE_CONVERTER` / `XVFB_BIN` environment variables
  2. `PATH`
  3. `~/.local/opt/oda-file-converter` and `~/.local/opt/xvfb`
  4. `/opt/oda-file-converter`

## Docker

The container packages Python 3.12, `ezdxf`, `pypdf`, `poppler-utils`, `Xvfb`, and the Qt6/XCB/OpenGL runtime libraries needed by ODA File Converter. Because ODA File Converter is proprietary, it is mounted read-only from the host at runtime instead of baked into the image (required only for `.dwg` files).

### Build

```bash
docker compose build
# or: docker build -t autocad-rebar-automation .
```

### Run with Docker Compose

Pass the host directory containing your PDF and drawing via `WORK_DIR` (target: separate output file; legacy `request_pipeline.py` currently updates drawings directly until Phase 4), and optionally override `ODA_DIR` if ODA File Converter is installed somewhere other than `~/.local/opt/oda-file-converter`:

```bash
WORK_DIR=/path/to/your/drawings docker compose run --rm rebar-pipeline \
  --pdf /data/schedule.pdf \
  --drawing /data/footings.dwg \
  --prompt "create the detailed reinforcement template for F1"
```

### Run with `docker run`

```bash
# DXF (no ODA mount needed)
docker run --rm \
  -v /path/to/your/drawings:/data \
  -v "$PWD/.tmp:/app/.tmp" \
  autocad-rebar-automation \
  --pdf /data/schedule.pdf \
  --drawing /data/footings.dxf \
  --prompt "create the detailed reinforcement template for F1"

# DWG (mount host ODA File Converter read-only)
docker run --rm \
  -v /path/to/your/drawings:/data \
  -v "$PWD/.tmp:/app/.tmp" \
  -v "$HOME/.local/opt/oda-file-converter:/opt/oda-file-converter:ro" \
  autocad-rebar-automation \
  --pdf /data/schedule.pdf \
  --drawing /data/footings.dwg \
  --prompt "create the detailed reinforcement template for F1"
```

To keep host file ownership on updated drawings and `.tmp/` reports, add `--user "$(id -u):$(id -g)"` (compose: `user: "${UID:-1000}:${GID:-1000}"`).

To run one of the standalone helper scripts inside the container, override the entrypoint:

```bash
docker compose run --rm --entrypoint python3 rebar-pipeline .opencode/tools/layer_config.py
```

## Usage

> **Mode note:** `build_template = false` is the default in `config.md`, so the commands below
> generate a manual drawing brief and leave the drawing untouched. Set `build_template = true`
> in `config.md` when you want the pipeline to create/update the embedded template (it will still
> stop before editing if any required data is missing).

### Option 1: Direct CLI (raw message)

Pass the PDF path, existing drawing path, and natural-language prompt in one message:

```bash
python3 .opencode/tools/request_pipeline.py \
  --raw '"/path/to/schedule.pdf" "/path/to/footings.dwg" create the detailed reinforcement template for F1'
```

### Option 2: Direct CLI (explicit flags)

```bash
python3 .opencode/tools/request_pipeline.py \
  --pdf /path/to/schedule.pdf \
  --drawing /path/to/footings.dwg \
  --prompt "create the detailed reinforcement template for F1" \
  --member F1 \
  --config config.md
```

### Option 3: Inside OpenCode

Use the registered slash command:

```text
/detail-reinforcement "/path/to/schedule.pdf" "/path/to/footings.dwg" create the detailed reinforcement template for F1
```

## Output Style & Prompt-Gated Options

By default, the generated `REBAR_DETAIL_<member>` block definition (embedded template) contains **the reinforcement diagram and dimensions only**. No block reference is inserted; use AutoCAD's block insert command to place `REBAR_DETAIL_<member>` if you want it on the sheet.

- **Plan view**: concrete outline, cover offset line, detected column outline + hatch, representative schematic bars with hooks/dots, real DXF `DIMENSION` entities (on the `DIM` layer), elevation/T.O.F marker (when present in the drawing or prompt), bar call-outs with underlined leaders, compact U-bar shape sketches, section marks, title, and scale.
- **Section view**: concrete outline, column stub, U-bars + transverse bar dots, thickness/width/column `DIMENSION` entities, cover annotation, T.O.F marker (when a value exists), bar call-outs, title, and scale.

Bar call-outs follow `N-Tdia-mark-spacing B1` when a real BBS mark number is found in the PDF, and `N-Tdia-spacing B1` otherwise (no invented mark numbers).

Optional elements are **off by default** and enabled only when your prompt asks for them:

| Extra element | Trigger keywords in prompt |
| --- | --- |
| Notes / assumptions / subtitle | `notes`, `assumptions`, `remarks`, `comments`, `wordings`, `verbose`, `explain`, `subtitle` |
| Bar Bending Schedule (BBS) table | `BBS`, `bar bending schedule`, `bending schedule`, `bar schedule` |
| Plan-only output (skip section) | `plan only`, `no section` |

## Layer & Workflow Configuration (`config.md`)

All entity layers and the workflow mode are governed by `config.md`:

- **Existing mapped layer found** (case/punctuation-insensitive, including aliases in `Also matches`): reused verbatim without altering its color or linetype. Property differences are logged under `layer_warnings`.
- **Mapped layer missing**: created with the Color/ACI and Line Type specified in `config.md`. Unavailable linetypes fall back to `Continuous` with a warning.
- **Missing or invalid `config.md`**: execution stops before touching any drawing.

### `build_template` flag

Under **Workflow settings** in `config.md`:

```markdown
| Setting | Value | Description |
| --- | --- | --- |
| build_template | false | true = check data then build template if complete; false = manual drawing brief only |
```

- **`false` (manual mode, default):** the drawing is not modified and no backup is written. The pipeline writes `manual_brief.md` / `manual_brief.json` under `.tmp/requests/<work-dir>/`, containing all confirmed data, a prominent missing-data list, the standard layer table, step-by-step plan and section drawing instructions with real dimensions/values, derived assumptions, and a QA checklist for a junior civil engineer. The JSON summary also embeds the structured `manual_brief`.
- **`true` (template mode):** the pre-build readiness stage runs first. Required data = footing width/length/thickness, cover, bottom reinforcement (both directions, diameter + spacing), top reinforcement (provided or explicitly marked none in schedule), column outline inside the footing in the drawing, and target footing label/footprint. If anything required is missing, the drawing is not edited; the summary returns `status: "blocked_missing_data"`, `ok: false`, and `missing_data` / `missing_required_for_template` with instructions. Only when complete does it create/update the template block definition.
- **Never fabricated:** missing cover, spacing, column defaults, mismatched bar tokens, absent top-bar directions, T.O.F levels or BBS marks are flagged rather than guessed.

Inspect the active layer mapping and flag at any time:

```bash
python3 .opencode/tools/layer_config.py
```

## Standalone Tools

Each helper script under `.opencode/tools/` can also be run individually for debugging or custom workflows:

| Script | Example usage |
| --- | --- |
| `resolve_request.py` | `python3 .opencode/tools/resolve_request.py --raw '"in.pdf" "in.dwg" detail F1'` |
| `extract_inputs.py` | `python3 .opencode/tools/extract_inputs.py /path/to/schedule.pdf` |
| `convert_dwg.py` | `python3 .opencode/tools/convert_dwg.py in.dwg --output out.dxf` (add `--to-dwg` for DXF → DWG) |
| `repair_structural_dxf.py` | `python3 .opencode/tools/repair_structural_dxf.py in.dxf --output clean.dxf --report repair.json` |
| `update_existing_reinforcement.py` | `python3 .opencode/tools/update_existing_reinforcement.py in.dxf --member F1 --spec spec.json --report report.json` |

## Verification & Safety Checklist

After each run, inspect the JSON summary (also saved under `.tmp/requests/<run-dir>/summary.json`):

- `ok`: `true` (manual brief generated or template built successfully); `false` when template mode is blocked by missing data or verification fails
- `mode`: `manual_brief` or `template_build`; `build_template`: matches `config.md`; `status`: `manual_brief_generated` / `blocked_missing_data` / `template_built` / `template_verification_failed`
- `ready_to_draw_manually` and `ready_to_build_template`: readiness flags
- `missing_data`: every missing/unconfirmed value with label, reason, how to supply, severity and block flags; in manual mode read `manual_brief_path` (`manual_brief.md`)
- In template mode: `template_only`: `true`; `template_present_after_reload`: `true`; `template_entity_count`: greater than 0; `added_handles`: `[]` and `removed_handles`: `[]` (no modelspace entity created, moved, or removed); `audit_errors`: `0`; `original_backup` points to the untouched pre-edit copy under `.tmp/backups/`
- `layers_used` and `block_entity_layers_verified`: contain only mapped standard layers from `config.md`
- `detail_options`, `column_source`, `level_info`, `layer_warnings`, and `assumptions`: reviewed for any flagged defaults or ambiguities

## Phase 4 Stage 1 / 1.1 / 1.2 / 1.3 — Source Safety Foundation (Hardened)

Two standalone Python standard-library utilities provide isolated job workspaces and hardened source-file safety primitives:

- **`.opencode/tools/file_integrity.py`** — streaming SHA-256 hashing (`1 MiB` buffer), regular-file & extension validation, fail-closed symlink inspection (unexpected `OSError` raises `UnsafePathError`; rejects symlinks by default when no `allowed_root` is supplied; detects dangling symlinks & symlink loops), filesystem identity snapshots (`is_symlink`, `resolved_path`, `st_dev`, `st_ino`, `mtime_ns`) complementing SHA-256 content checks, directory containment checks (`is_within_directory` / `is_path_within`), protected-input detection, `output/` path validation, atomic temp+`fsync` publishing via `os.link()` (no-overwrite) / `os.replace()` (overwrite) with temp cleanup, and TOCTOU-mitigated `write_safe_output_bytes()`.
- **`.opencode/tools/job_manager.py`** — creates isolated `.tmp/jobs/<job_id>/` workspaces (`input/`, `input/documents/`, `working/`, `artifacts/`, `output/`, `reports/`, `logs/`), preserves original drawing/document filenames and extensions, rejects duplicate job IDs and duplicate document filenames, atomically copies inputs, cleans up partial directories on failure, writes backward-compatible `artifacts/job_manifest.json` (`schema_version: "1.0"`, timezone-aware ISO-8601 `created_at` / `last_verified_at`, relative internal paths, validated optional `identity`/`copy_identity`, `source_integrity`, `integrity_failures`, **no approval records yet**), binds `verify_job_integrity()` to the exact single-read manifest snapshot digest (`snapshot_sha256` checked under `fcntl.flock` before persisting — raising `ManifestConflictError` instead of applying stale results to a newer manifest), and exposes blocking guard `require_job_integrity()` plus `write_job_output_bytes()`.

> **Honest security & platform limitations:**
> - Atomic no-overwrite creation relies on POSIX `os.link()`; filesystems without hardlink support fail explicitly rather than falling back to non-atomic writes.
> - Manifest locking uses kernel-managed POSIX `fcntl.flock` on a persistent `.job_manifest.lock` file (auto-released on crash). Non-POSIX platforms lacking `fcntl` fall back to `O_CREAT | O_EXCL` (a hard crash outside POSIX can leave a stale lock file).
> - Directory `fsync` is best-effort on POSIX and unavailable on some platforms (e.g., Windows).
> - Complete kernel-level race-free protection across arbitrary external tools (such as ODA File Converter or `ezdxf.saveas(path)`) is not achievable purely in portable Python; `write_safe_output_bytes()` narrows the TOCTOU window rather than eliminating every OS-level race.
> - Filesystem identity checks (`st_dev`/`st_ino`) supplement — never replace — SHA-256 content verification; platforms returning missing/zero inode metadata degrade gracefully to `None`.

### CLI Usage

```bash
# 1. Initialize an isolated job workspace (originals are never modified)
python3 .opencode/tools/job_manager.py init \
  --drawing /path/to/drawing.dwg \
  --doc /path/to/schedule.pdf \
  --doc /path/to/bbs.xlsx \
  --member F1

# 2. Inspect job manifest and directory layout
python3 .opencode/tools/job_manager.py inspect <job_id>

# 3. Verify SHA-256 integrity of job copies (and originals)
python3 .opencode/tools/job_manager.py verify <job_id>

# 4. Validate a proposed output path strictly inside output/
python3 .opencode/tools/job_manager.py validate-output <job_id> --output footing_detail.dxf
```

### Tests

Synthetic unit tests live in `tests/test_file_integrity.py` and `tests/test_job_manager.py` (no client drawings used; compatible with both `unittest` and `pytest`):

```bash
python3 -m unittest discover -s tests -v
# or (when pytest is installed): pytest -q
```

### Legacy Script Overwrite Risks (NOT Yet Integrated)

Stage 1 is **not yet wired** into legacy scripts. These scripts still carry overwrite/lossy-recovery risks:

- `request_pipeline.py` — overwrites the original DWG via `dxf_to_dwg(readable, drawing)` (line 525) and copies repaired DXF over the original via `shutil.copy2(readable, drawing)` (line 561).
- `convert_dwg.py` — copies converted output directly to `dst` (line 144) with no `output != input` guard.
- `repair_structural_dxf.py` — lossy rebuild (hardcodes `doc.units = 4`, drops handles/paperspace/styles/XDATA/non-`CIRCLE` blocks, explodes `DIMENSION`s to `"S-DIM"`, replaces missing `INSERT`s with circles) with no `output != input` guard.
- `update_existing_reinforcement.py` — saves directly over `drawing_path` (line 1072) with no `--output` flag.

## Phase 4 Stage 2.1 — Standardized Artifact Contracts (Standalone)

Versioned JSON contracts standardize communication across `orchestrator`, `document`, `cad`, and `verification` without adding external dependencies:

- **Schemas (`schemas/`):** Draft 2020-12 JSON Schemas for `artifact-envelope`, `source-reference`, `issue`, `document-extraction`, `cad-inspection`, `repair-report`, and `verification-report`.
- **`.opencode/tools/artifact_contracts.py`:** centralized enumerations (`ARTIFACT_STATUSES`, `ISSUE_SEVERITIES`, `PROVENANCE_LABELS`, `CAD_INTEGRITY_STATUSES`), strict stdlib validation (no silent coercion, timezone-aware ISO-8601 timestamps, `MISSING` requires `null`, `INFERRED` never counts as `APPROVED`, conflicts require >= 2 source references, verification keeps `NOT_CERTIFIED_REQUIRES_ENGINEER_REVIEW`).
- **`.opencode/tools/artifact_io.py`:** reuses Stage 1 `file_integrity.py` and `job_manager.py` to validate before writing, reject writes outside `.json` files in `artifacts/`, `reports/`, or `logs/`, block manifest/input/output/working overwrites and symlinks, publish atomically, and return SHA-256 digests.

```bash
# Validate an existing artifact JSON file
python3 .opencode/tools/artifact_io.py validate path/to/artifact.json --job-id <job_id> --type cad_inspection

# Inspect validated artifact metadata
python3 .opencode/tools/artifact_io.py inspect path/to/artifact.json

# Validate and atomically write an artifact into a job workspace
python3 .opencode/tools/artifact_io.py write \
  --input payload.json \
  --job <job_id> \
  --output artifacts/cad_inspection.json
```

> **Integration note:** Stage 2.1 is standalone; agent and `request_pipeline.py` integration is pending later Phase 4 stages.

## Transitional Implementation Gaps (Pending Later Phase 4 Stages)

Implemented in Stage 1:
- Isolated job workspace manager (`.tmp/jobs/<job_id>/`) and versioned `job_manifest.json` persistence.
- Source immutability primitives, streaming SHA-256 verification, symlink/traversal/output-path guards, and atomic writes (standalone CLIs — not yet integrated into `request_pipeline.py`).

Implemented in Stage 2.1:
- Standardized artifact schemas (`schemas/`), strict stdlib validators (`.opencode/tools/artifact_contracts.py`), and safe JSON artifact reader/writer CLI (`.opencode/tools/artifact_io.py`) — standalone, not yet wired into agents or `request_pipeline.py`.

Still pending:
- Integration of Stage 1 guards and Stage 2.1 contracts into `request_pipeline.py` and CAD/conversion/repair scripts.
- Non-destructive DXF recovery and preservation audit.
- Approval-record validation and hash-change invalidation.
- PDF page-level provenance (`extract_inputs.py` currently reports total page count only).
- Excel extraction via `openpyxl`.
- Independent read-only output verification CLI (`verify_output.py`).
- Safe sequential CLI orchestration fallback without source-overwrite paths.
- Geometry matching and engineering rule refactoring.

## Git Hygiene

`.gitignore` excludes `.tmp/`, Python caches/virtual environments, `.env` files, and CAD/PDF files (`*.dwg`, `*.dxf`, `*.pdf`, `*.bak`, `*.dwl`, `*.dwl2`, `*.sv$`) so client drawings and temporary conversions are not committed by mistake.
