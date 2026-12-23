# AutoCAD Rebar Automation

Update **existing** AutoCAD `.dwg` or `.dxf` drawings **in place** with standardized footing reinforcement details extracted from structural PDF schedules. Designed to work both as a standalone Python CLI and directly inside **OpenCode** via the `/detail-reinforcement` command.

> **Engineering Notice:** Generated details are intended to assist CAD drafting and must be reviewed and approved by a qualified structural engineer before construction. Ambiguous or missing schedule data (such as cover or hook assumptions) is explicitly flagged in the JSON report instead of fabricated.

## Features

- **In-place drawing updates** — edits only the requested member's `REBAR_DETAIL_<member>` block and its block reference; all other entities remain untouched (`removed_handles` stays empty).
- **Automatic backups & verification** — backs up the original drawing under `.tmp/backups/`, runs DXF audit checks, and verifies DWG round-trip reloads.
- **Native DWG & DXF support** — converts `.dwg` ↔ `.dxf` automatically via **ODA File Converter** + **Xvfb** (headlessly on Linux) and writes back over the same `.dwg` path.
- **PDF schedule extraction** — parses Foundation Schedule data and BBS bar marks (when present) using `pdftotext -layout` with `pypdf` fallback.
- **Enforced CAD layer standard** — reads `config.md` before every edit via `layer_config.py`. Reuses existing mapped layers without modifying their color/linetype (reporting mismatches as warnings) and never creates ad-hoc entity layers like `REBAR_DETAIL_F1`.
- **Smart footing-adjacent placement** — locates the target footing in the drawing and places the grouped detail block right next to it with collision checking (`placement_collisions`).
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
    └── tools/
        ├── request_pipeline.py             # End-to-end pipeline (PDF + drawing + prompt → in-place update)
        ├── resolve_request.py              # Parses a raw message into PDF path, drawing path, and prompt
        ├── extract_inputs.py               # Extracts text and foundation schedule specs from PDFs
        ├── layer_config.py                 # Loads and enforces layer mappings from config.md
        ├── convert_dwg.py                  # DWG ↔ DXF conversion via ODA File Converter + Xvfb
        ├── repair_structural_dxf.py        # Structural DXF cleanup/repair helper
        └── update_existing_reinforcement.py # Builds and places the grouped detail block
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
  --prompt "add the detailed reinforcement diagram for F1 near its footing plan"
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
  --prompt "add the detailed reinforcement diagram for F1 near its footing plan"

# DWG (mount host ODA File Converter read-only)
docker run --rm \
  -v /path/to/your/drawings:/data \
  -v "$PWD/.tmp:/app/.tmp" \
  -v "$HOME/.local/opt/oda-file-converter:/opt/oda-file-converter:ro" \
  autocad-rebar-automation \
  --pdf /data/schedule.pdf \
  --drawing /data/footings.dwg \
  --prompt "add the detailed reinforcement diagram for F1 near its footing plan"
```

To keep host file ownership on updated drawings and `.tmp/` reports, add `--user "$(id -u):$(id -g)"` (compose: `user: "${UID:-1000}:${GID:-1000}"`).

To run one of the standalone helper scripts inside the container, override the entrypoint:

```bash
docker compose run --rm --entrypoint python3 rebar-pipeline .opencode/tools/layer_config.py
```

## Usage

### Option 1: Direct CLI (raw message)

Pass the PDF path, existing drawing path, and natural-language prompt in one message:

```bash
python3 .opencode/tools/request_pipeline.py \
  --raw '"/path/to/schedule.pdf" "/path/to/footings.dwg" add the detailed reinforcement diagram for F1 near its footing plan'
```

### Option 2: Direct CLI (explicit flags)

```bash
python3 .opencode/tools/request_pipeline.py \
  --pdf /path/to/schedule.pdf \
  --drawing /path/to/footings.dwg \
  --prompt "add the detailed reinforcement diagram for F1 near its footing plan" \
  --member F1 \
  --position auto \
  --config config.md
```

### Option 3: Inside OpenCode

Use the registered slash command:

```text
/detail-reinforcement "/path/to/schedule.pdf" "/path/to/footings.dwg" add the detailed reinforcement diagram for F1 near its footing plan
```

## Output Style & Prompt-Gated Options

By default, the generated `REBAR_DETAIL_<member>` block contains **the reinforcement diagram and dimensions only**:

- **Plan view**: concrete outline, cover offset line, detected column outline + hatch, representative schematic bars with hooks/dots, real DXF `DIMENSION` entities (on the `DIM` layer), elevation/T.O.F marker (when present in the drawing or prompt), bar call-outs with underlined leaders, compact U-bar shape sketches, section marks, title, and scale.
- **Section view**: concrete outline, column stub, U-bars + transverse bar dots, thickness/width/column `DIMENSION` entities, cover annotation, T.O.F marker (when a value exists), bar call-outs, title, and scale.

Bar call-outs follow `N-Tdia-mark-spacing B1` when a real BBS mark number is found in the PDF, and `N-Tdia-spacing B1` otherwise (no invented mark numbers).

Optional elements are **off by default** and enabled only when your prompt asks for them:

| Extra element | Trigger keywords in prompt |
| --- | --- |
| Notes / assumptions / subtitle | `notes`, `assumptions`, `remarks`, `comments`, `wordings`, `verbose`, `explain`, `subtitle` |
| Bar Bending Schedule (BBS) table | `BBS`, `bar bending schedule`, `bending schedule`, `bar schedule` |
| Plan-only output (skip section) | `plan only`, `no section` |

## Layer Configuration (`config.md`)

All entity layers are governed by `config.md`:

- **Existing mapped layer found** (case/punctuation-insensitive, including aliases in `Also matches`): reused verbatim without altering its color or linetype. Property differences are logged under `layer_warnings`.
- **Mapped layer missing**: created with the Color/ACI and Line Type specified in `config.md`. Unavailable linetypes fall back to `Continuous` with a warning.
- **Missing or invalid `config.md`**: execution stops before touching any drawing.

Inspect the active layer mapping at any time:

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

- `ok`: `true`
- `removed_handles`: `[]` (no unrelated entities deleted)
- `audit_errors`: `0`
- `placement`: `near-member` with `placement_collisions: 0`
- `layers_used` and `block_entity_layers_verified`: contain only mapped standard layers from `config.md`
- `detail_options`, `column_source`, `level_info`, `layer_warnings`, and `assumptions`: reviewed for any flagged defaults or ambiguities
- `original_backup`: points to the untouched pre-edit copy under `.tmp/backups/`

## Git Hygiene

`.gitignore` excludes `.tmp/`, Python caches/virtual environments, `.env` files, and CAD/PDF files (`*.dwg`, `*.dxf`, `*.pdf`, `*.bak`, `*.dwl`, `*.dwl2`, `*.sv$`) so client drawings and temporary conversions are not committed by mistake.
