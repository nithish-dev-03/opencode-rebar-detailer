# AutoCAD Rebar Automation

Update **existing** AutoCAD `.dwg` or `.dxf` drawings **in place** by saving standardized footing reinforcement detail **template blocks** (`REBAR_DETAIL_<member>`) extracted from structural PDF schedules. No block reference/INSERT is created or pasted; insert the template block manually from AutoCAD when needed. Designed to work both as a standalone Python CLI and directly inside **OpenCode** via the `/detail-reinforcement` command.

> **Engineering Notice:** Generated details are intended to assist CAD drafting and must be reviewed and approved by a qualified structural engineer before construction. Ambiguous or missing schedule data (such as cover or hook assumptions) is explicitly flagged in the JSON report instead of fabricated.

## Features

- **Workflow switch (`build_template` in `config.md`)** — controls the pre-build stage:
  - `false` (default): do not edit the drawing; produce a detailed junior-engineer manual drawing brief (confirmed dimensions/reinforcement, missing-data flags, layer table, step-by-step plan/section instructions and QA checklist).
  - `true`: run the data-readiness check first, then build/update the embedded template only if every required value is available; otherwise stop without editing and report exactly what is missing.
- **No fabricated defaults** — missing cover, bar spacing, column outline, top reinforcement status, levels or BBS marks are reported as missing instead of invented.
- **In-place template updates** — edits only the requested member's `REBAR_DETAIL_<member>` block definition; no block reference/INSERT is created, moved, or removed, and all modelspace entities remain untouched (`added_handles` and `removed_handles` stay empty).
- **Automatic backups & verification** — backs up the original drawing under `.tmp/backups/`, runs DXF audit checks, and verifies DWG round-trip reloads.
- **Native DWG & DXF support** — converts `.dwg` ↔ `.dxf` automatically via **ODA File Converter** + **Xvfb** (headlessly on Linux) and writes back over the same `.dwg` path.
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
    ├── commands/
    │   └── detail-reinforcement.md         # Slash command template for OpenCode
    ├── engineering/
    │   ├── default_rules.yaml              # Versioned engineering & drafting rule set (requires review)
    │   ├── models.py                       # Provenance, Approval, OutputMode, TraceableValue dataclasses
    │   ├── rules.py                        # Strict YAML rule loader & unit/range validator
    │   ├── rule_registry.py                # Versioned rule-set registry & lookup
    │   ├── footing_rules.py                # Footing drafting conventions & secondary offset bindings
    │   ├── reinforcement_calculations.py   # Deterministic, traceable bar calculations
    │   └── validation.py                   # Engineering validation & DETAILED mode approval gate
    └── tools/
        ├── request_pipeline.py             # End-to-end hardened pipeline
        ├── dxf_repair_service.py           # Non-destructive DXF repair & preservation audit
        ├── geometry_matching_service.py    # Scored, rotation-aware, ambiguity-checked geometry matcher
        ├── resolve_request.py              # Parses a raw message into PDF path, drawing path, and prompt
        ├── extract_inputs.py               # Extracts text and foundation schedule specs from PDFs
        ├── detail_readiness.py             # Pre-build readiness checks + junior-engineer manual drawing brief
        ├── layer_config.py                 # Loads and enforces layer mappings and workflow settings from config.md
        ├── convert_dwg.py                  # DWG ↔ DXF conversion via ODA File Converter + Xvfb
        ├── repair_structural_dxf.py        # Backward-compatible CLI wrapper for dxf_repair_service
        └── update_existing_reinforcement.py # Builds and saves the template-only detail block definition
tests/                                      # Unit & integration tests (unittest/pytest compatible)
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

Pass the host directory containing your PDF and drawing via `WORK_DIR` (updated in place), and optionally override `ODA_DIR` if ODA File Converter is installed somewhere other than `~/.local/opt/oda-file-converter`:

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

## Hardened Architecture & Safety Controls

### Non-destructive DXF repair (`dxf_repair_service.py`)

- Preserves the original file's SHA-256 and copies it untouched to `<work-dir>/input/original.<ext>`.
- Loads via `ezdxf.readfile()` → `ezdxf.recover.readfile()` → controlled fallback reconstruction on a separate working copy under `<work-dir>/working/`.
- Compares DXF version, `$INSUNITS`, layer properties (on/frozen/locked/color/linetype), blocks, modelspace types/handles, paperspace layouts, dimensions, text/styles, dimstyles, linetypes, appids, XDATA, and proxy/unsupported entities.
- Repair statuses: `VALID`, `RECOVERABLE`, `REPAIRED`, `PARTIALLY_RECOVERED`, `INVALID`, `RECOVERY_FAILED`.
- Writes separate deliverables under `<work-dir>/output/<stem>_<member>_detail.<ext>` by default. Overwriting the source requires explicit `--allow-overwrite-source` and is blocked whenever repair was performed.

### Scored, ambiguity-aware geometry matching (`geometry_matching_service.py`)

- Supports `LWPOLYLINE`, `POLYLINE`, 4-`LINE` loops (including rotated geometry), `INSERT` block references, and nested blocks (via `ezdxf` `virtual_entities()`).
- Computes independent factor scores (`label`, `layer`, `geometry`, `dimension`, `proximity`, `shape`, `transform`) with configurable thresholds:
  - `--min-match-confidence` (default `0.65`)
  - `--min-ambiguity-gap` (default `0.08`)
  - `--dim-tolerance` (default `0.05` / 5%)
- Statuses: `MATCHED`, `AMBIGUOUS`, `NO_MATCH`, `DIMENSION_MISMATCH`, `INVALID_GEOMETRY`. Matching stops template creation when ambiguous or mismatched.

### Centralized engineering rules (`.opencode/engineering/`)

- All formulas, tolerances, and drafting conventions live in `.opencode/engineering/default_rules.yaml` (`footing_reinforcement_default` v`1.0.0`, `status: requires_engineer_approval`).
- Every calculated value produces a traceable record (`rule_id`, `rule_version`, `formula`, `inputs`, `calculation_status`, `provenance`, `requires_review`).
- Output modes (`--output-mode`): `PRELIMINARY` (default), `SCHEMATIC`, `DETAILED`. `DETAILED` mode blocks on any missing input or unapproved rule.
- Pass `--rules /path/to/custom_rules.yaml` and `--rule-version X.Y.Z` to use a reviewed rule set.

### Running Tests

```bash
python3 -m unittest discover -s tests -v
```

### Limitations & Engineer Review Requirement

- Software validation (audit errors, SHA-256 checks, geometry confidence scores, rule schema checks) is **not** structural engineering approval.
- All outputs remain marked `requires_engineer_review: true` until reviewed and signed off by a qualified structural engineer.
- Last-resort raw reconstruction cannot guarantee lossless restoration of handles, paperspace viewports, XDATA, or proprietary proxy entities and is always flagged `PARTIALLY_RECOVERED`.
- `pytest` and `ruff` are not bundled in the base environment; tests use stdlib `unittest` (and remain `pytest`-discoverable).

## Git Hygiene

`.gitignore` excludes `.tmp/`, Python caches/virtual environments, `.env` files, and CAD/PDF files (`*.dwg`, `*.dxf`, `*.pdf`, `*.bak`, `*.dwl`, `*.dwl2`, `*.sv$`) so client drawings and temporary conversions are not committed by mistake.
