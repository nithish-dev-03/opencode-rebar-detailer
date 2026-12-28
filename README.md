# AutoCAD Rebar Automation

Update **existing** AutoCAD `.dwg` or `.dxf` drawings **in place** by saving standardized footing reinforcement detail **template blocks** (`REBAR_DETAIL_<member>`) extracted from structural PDF schedules. No block reference/INSERT is created or pasted; insert the template block manually from AutoCAD when needed. Runs identically on **Windows** and **Linux** as a standalone Python CLI (`python -m rebar_detailer`) and inside **OpenCode** via `/detail-reinforcement`.

> **Engineering Notice:** Generated details are intended to assist CAD drafting and must be reviewed and approved by a qualified structural engineer before construction. Ambiguous or missing schedule data (such as cover or hook assumptions) is explicitly flagged in the JSON report instead of fabricated.

## Supported Platforms & Python Version

- **Operating systems:** Windows 10/11 (PowerShell or cmd) and Linux (Bash/POSIX)
- **Python version:** **Python 3.12 recommended** (tested baseline; minimum supported is Python 3.10+)
- **Core architecture:** OpenCode instructions orchestrate workflows; Python (`rebar_detailer` + `.opencode/tools`) handles all cross-platform path resolution, validation, conversion, extraction, drafting, and diagnostics.
- **Interpreter rule:** Always run commands through the project virtual environment (`.venv\Scripts\python.exe` on Windows, `.venv/bin/python` on Linux). The CLI refuses to silently fall back to an unrelated global Python installation when `.venv` is missing or invalid.

## Setup (using `uv`)

This project uses **`uv`** with `pyproject.toml` and `.python-version` (`3.12`). `uv` installs the exact Python version and manages `.venv` automatically on both Windows and Linux.

### Windows (PowerShell)

```powershell
# 1. Install uv
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
# (Alternative: winget install --id=astral-sh.uv -e)

# 2. Restart PowerShell (or refresh PATH), then verify uv
uv --version

# 3. Install Python 3.12 (pinned by .python-version)
uv python install 3.12

# 4. Create .venv and install project dependencies
uv sync

# 5. Verify environment, dependencies, and external tools
.venv\Scripts\python.exe -m rebar_detailer doctor
```

Optional: activate `.venv` in your current PowerShell session:

```powershell
.\.venv\Scripts\Activate.ps1
```

### Linux / macOS (Bash)

```bash
# 1. Install uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Reload shell (or export PATH="$HOME/.local/bin:$PATH"), then verify uv
uv --version

# 3. Install Python 3.12 (pinned by .python-version)
uv python install 3.12

# 4. Create .venv and install project dependencies
uv sync

# 5. Verify environment, dependencies, and external tools
.venv/bin/python -m rebar_detailer doctor
```

Optional: activate `.venv` in your current Bash session:

```bash
source .venv/bin/activate
```

`pyproject.toml` (and `requirements.txt` for compatibility) installs:
- `ezdxf>=1.3.0`
- `pypdf>=4.0.0`

> Do **not** rely on automatic package installation (`uv sync` / `uv add` / `pip install`) during agent runs. Run `uv sync` once during setup, then invoke the exact `.venv` interpreter (or `uv run --no-sync python`) for every command.

### Common `uv` Commands

| Task | Command |
| --- | --- |
| Install Python 3.12 | `uv python install 3.12` |
| List installed/available Pythons | `uv python list` |
| Create/update `.venv` and install deps | `uv sync` |
| Recreate `.venv` cleanly with Python 3.12 | `uv sync --python 3.12 --reinstall` |
| Run CLI without syncing | `uv run --no-sync python -m rebar_detailer doctor` |
| Update lockfile after changing `pyproject.toml` | `uv lock` |
| Regenerate `requirements.txt` from lockfile | `uv export --no-hashes --no-dev -o requirements.txt` |

### External Tools

#### PDF extraction (`pdftotext` — optional)
- On Linux: install `poppler-utils` (`sudo apt install poppler-utils`) for layout-preserving table extraction via `pdftotext -layout`.
- On Windows or when `pdftotext` is absent: `pypdf` is used automatically as a fallback.

#### ODA File Converter (required only for native `.dwg` files)
Native `.dwg` files are **never** passed directly to `ezdxf`. Both Windows and Linux use ODA File Converter to round-trip `.dwg` ↔ `.dxf`:

- **Windows:**
  - Install ODA File Converter (standard path under `C:\Program Files\ODA\ODAFileConverter*\ODAFileConverter.exe`).
  - **Xvfb is not required on Windows.**
  - Discovered automatically from:
    1. `ODA_FILE_CONVERTER` environment variable
    2. `PATH`
    3. `%PROGRAMFILES%\ODA\ODAFileConverter*\ODAFileConverter.exe`
    4. `%PROGRAMFILES(X86)%\ODA\ODAFileConverter*\ODAFileConverter.exe`
    5. `%LOCALAPPDATA%\Programs\ODA\ODAFileConverter*\ODAFileConverter.exe` (and `%LOCALAPPDATA%\ODA\...`)
- **Linux / POSIX:**
  - Install ODA File Converter and `xvfb` (`sudo apt install xvfb`).
  - Discovered automatically from:
    1. `ODA_FILE_CONVERTER` / `XVFB_BIN` environment variables
    2. `PATH`
    3. `~/.local/opt/oda-file-converter/ODAFileConverter` and `~/.local/opt/xvfb/Xvfb`
    4. `/opt/oda-file-converter/ODAFileConverter` and `/usr/bin/ODAFileConverter`

Override explicitly if installed in a custom directory:

```powershell
# Windows (PowerShell)
$env:ODA_FILE_CONVERTER = "C:\path\to\ODAFileConverter.exe"
```

```bash
# Linux (Bash)
export ODA_FILE_CONVERTER="/path/to/ODAFileConverter"
export XVFB_BIN="/usr/bin/Xvfb"
```

## Input Requirements

- **PDF schedule (`.pdf`):** must exist, be readable, have a `.pdf` extension, and contain a valid `%PDF-` header. Relative paths resolve against `--base-dir` (or current working directory). Paths with spaces are supported.
- **CAD drawing (`.dxf` or `.dwg`):** must exist, be readable, and match its actual content signature:
  - Native DWG files are detected by their `AC10xx` header. A DWG file renamed to `.dxf` is rejected (`INVALID_DWG_DXF`) instead of being passed to `ezdxf`.
  - DXF files must contain valid ASCII DXF (`0/SECTION`, `999/...`) or binary DXF headers.
  - When a DWG is supplied, ODA availability is verified **before** extraction or inspection runs.

## Usage

> **Mode note:** `build_template = false` is the default in `config.md`, so the commands below generate a manual drawing brief and leave the drawing untouched. Set `build_template = true` in `config.md` to create/update the embedded template (still blocked automatically if any required engineering data is missing).

### Windows (PowerShell)

```powershell
# Diagnostics
.venv\Scripts\python.exe -m rebar_detailer doctor

# Preflight only (no pipeline execution, no drawing edits)
.venv\Scripts\python.exe -m rebar_detailer preflight `
  --pdf "C:\path\with spaces\schedule.pdf" `
  --drawing "C:\path\with spaces\footings.dwg"

# Full run (explicit flags)
.venv\Scripts\python.exe -m rebar_detailer run `
  --pdf "C:\path\with spaces\schedule.pdf" `
  --drawing "C:\path\with spaces\footings.dwg" `
  --prompt "create the detailed reinforcement template for F1"
```

### Linux / macOS (Bash)

```bash
# Diagnostics
.venv/bin/python -m rebar_detailer doctor

# Preflight only (no pipeline execution, no drawing edits)
.venv/bin/python -m rebar_detailer preflight \
  --pdf "/path/with spaces/schedule.pdf" \
  --drawing "/path/with spaces/footings.dwg"

# Full run (explicit flags)
.venv/bin/python -m rebar_detailer run \
  --pdf "/path/with spaces/schedule.pdf" \
  --drawing "/path/with spaces/footings.dwg" \
  --prompt "create the detailed reinforcement template for F1"

# Full run (raw message)
.venv/bin/python -m rebar_detailer run \
  --raw '"/path/schedule.pdf" "/path/footings.dwg" create the detailed reinforcement template for F1'
```

### Inside OpenCode

```text
/detail-reinforcement "/path/to/schedule.pdf" "/path/to/footings.dwg" create the detailed reinforcement template for F1
```

## CLI Subcommands

| Command | Purpose |
| --- | --- |
| `doctor` (alias `env`) | Detect OS/shell, validate `.venv` Python, version, installed packages, and external tools |
| `preflight` | Validate PDF signature, DWG/DXF content format, `config.md`, and ODA availability |
| `resolve` | Parse a raw user message into PDF path, drawing path, and prompt |
| `layers` | Print active `config.md` layer mappings and `build_template` flag |
| `extract` | Extract PDF text and parsed Foundation Schedule rows |
| `convert` | Convert DWG ↔ DXF via ODA File Converter (`--to-dwg` for DXF → DWG) |
| `run` | Run bootstrap → preflight → readiness check → manual brief or template build |

Legacy standalone scripts under `.opencode/tools/` (such as `request_pipeline.py`, `convert_dwg.py`, `layer_config.py`, `resolve_request.py`, `extract_inputs.py`, `repair_structural_dxf.py`, `update_existing_reinforcement.py`) remain available for backward compatibility.

## Error Codes & Troubleshooting

All deterministic failures return structured JSON with `ok: false`, `error_code`, `message`, `retryable: false`, and an actionable `hint` (plus `setup_command` for environment errors).

| Error Code | Exit Code | Cause & Resolution |
| --- | ---: | --- |
| `PYTHON_NOT_FOUND` | 11 | Project `.venv` interpreter missing. Run the printed `setup_command` to create `.venv` and install `requirements.txt`. |
| `ENVIRONMENT_NOT_READY` | 10 | Invalid project root, broken `.venv` interpreter, unsupported Python version (`<3.10`), or missing `config.md`. |
| `DEPENDENCY_MISSING` | 12 | Required package in `requirements.txt` missing or outdated in `.venv`. Run the printed `setup_command`. |
| `INPUT_FILE_NOT_FOUND` | 20 | Supplied PDF or drawing path does not exist. Confirm the exact path with the user (do not search drives). |
| `INVALID_PDF` | 21 | Unreadable file, wrong extension, missing `%PDF-` header, or empty/image-only PDF text. Supply a valid text-based PDF. |
| `INVALID_DWG_DXF` | 22 | Unreadable drawing, wrong extension, invalid CAD header, or native DWG disguised as `.dxf`. Supply a valid DXF/DWG. |
| `CONVERTER_NOT_FOUND` | 30 | Native DWG requires ODA File Converter (and Xvfb on Linux). Install it or set `ODA_FILE_CONVERTER` / `XVFB_BIN`. |
| `CONVERSION_FAILED` | 31 | ODA returned non-zero, timed out, or produced empty/invalid output. Inspect `message` and `details`. |
| `PIPELINE_FAILED` | 1 | Missing member mark in prompt/schedule or unexpected verification error. Check `message` and `summary.json`. |

## Performance Instrumentation

Every `doctor`, `preflight`, and `run` invocation reports structured execution timings (`timings`, in seconds) and counters (`counters`) — also saved inside `.tmp/requests/<run-dir>/summary.json`:

- `environment_bootstrap_s` — OS/shell detection, project root check, external tool discovery
- `dependency_validation_s` — Python version and `requirements.txt` check
- `file_validation_s` — PDF/drawing existence, readability, header inspection, converter readiness
- `dwg_conversion_s` — ODA File Converter execution time (0 when input is DXF)
- `document_extraction_s` — PDF text extraction (`pdftotext` or `pypdf`) and schedule parsing
- `drawing_inspection_s` — read-only inspection of footing/column/level data
- `ai_processing_s` — reserved for AI orchestration duration (`0.0` in standalone CLI runs)
- `total_pipeline_s` — total wall-clock pipeline execution time
- `retry_count`, `failed_command_count`, `command_count` — subprocess retry/failure counts

No API keys, credentials, or raw PDF document contents are written into timing logs.

## Docker

The container uses `uv` during `docker compose build` to install dependencies and sets `REBAR_ALLOW_SYSTEM_PYTHON=1` explicitly because Python 3.12, `ezdxf`, `pypdf`, `poppler-utils` (`pdftotext`/`pdfinfo`), `Xvfb`, and Qt/XCB runtime libraries are baked directly into the image without a `.venv`. There is no extra install step after `docker compose build`.

`compose.yaml` defines the one-shot service `rebar-pipeline` (use `docker compose run --rm`, not `docker compose up`) with these mounts:

- `WORK_DIR` → `/data` (directory containing your PDF schedule and drawing)
- `./.tmp` → `/app/.tmp` (reports, manual briefs, backups)
- `ODA_DIR` → `/opt/oda-file-converter:ro` (defaults to `${HOME}/.local/opt/oda-file-converter`; required only for native `.dwg` files)

### Build

```bash
docker compose build
```

### Run on Linux (Bash)

```bash
# Check container environment and external tools
docker compose run --rm rebar-pipeline doctor

# Check active config.md layers and build_template flag
docker compose run --rm rebar-pipeline layers

# Optional preflight check (no drawing edits)
WORK_DIR=/path/to/your/drawings docker compose run --rm rebar-pipeline preflight \
  --pdf /data/schedule.pdf \
  --drawing /data/footings.dwg

# Run the full pipeline (add ODA_DIR=/custom/oda if not in ~/.local/opt/oda-file-converter)
WORK_DIR=/path/to/your/drawings docker compose run --rm rebar-pipeline run \
  --pdf /data/schedule.pdf \
  --drawing /data/footings.dwg \
  --prompt "create the detailed reinforcement template for F1"

# Keep host file ownership on updated drawings and .tmp/ reports
WORK_DIR=/path/to/your/drawings docker compose run --rm --user "$(id -u):$(id -g)" rebar-pipeline run \
  --pdf /data/schedule.pdf \
  --drawing /data/footings.dwg \
  --prompt "create the detailed reinforcement template for F1"

# PDF-only schedule extraction (no drawing/ODA needed)
WORK_DIR=/path/to/pdf-folder docker compose run --rm rebar-pipeline extract \
  /data/schedule.pdf
```

### Run on Windows (PowerShell)

```powershell
# Check container environment
docker compose run --rm rebar-pipeline doctor

# Run with a DXF file (no ODA mount needed)
$env:WORK_DIR = "C:\path\to\folder-with-pdf-and-dxf"
docker compose run --rm rebar-pipeline run `
  --pdf "/data/schedule.pdf" `
  --drawing "/data/footings.dxf" `
  --prompt "create the detailed reinforcement template for F1"
```

If your PDF and drawing are in different host folders, place them in one directory for `WORK_DIR` or pass separate `-v` mounts with `docker run`.

> **Important for `.dwg` in Docker on Windows:** The container is Linux, so `ODA_DIR` must point to the **Linux** ODA File Converter build (not a Windows `.exe`). On Windows, either install the Windows ODA File Converter and run `.venv\Scripts\python.exe -m rebar_detailer` natively, or export your `.dwg` to `.dxf` before running in Docker.

### Direct `docker run` (DXF)

```bash
docker run --rm \
  -v /path/to/your/drawings:/data \
  -v "$PWD/.tmp:/app/.tmp" \
  autocad-rebar-automation run \
  --pdf /data/schedule.pdf \
  --drawing /data/footings.dxf \
  --prompt "create the detailed reinforcement template for F1"
```

## Project Structure

```text
.
├── AGENTS.md                                # Cross-platform OpenCode rules
├── config.md                                # Single source of truth for CAD layers & build_template flag
├── compose.yaml                             # Docker Compose service
├── Dockerfile                               # Python 3.12 + poppler-utils + Xvfb + Qt/XCB runtime
├── opencode.jsonc                           # OpenCode /detail-reinforcement command config
├── .python-version                          # Pinned Python version for uv (3.12)
├── pyproject.toml                           # Project metadata & dependencies for uv
├── requirements.txt                         # Synced pip-compatible dependency list
├── rebar_detailer/
│   ├── __init__.py
│   └── __main__.py                          # Unified cross-platform CLI (python -m rebar_detailer)
├── .opencode/
│   ├── commands/
│   │   └── detail-reinforcement.md          # Slash command workflow template
│   └── tools/
│       ├── env_bootstrap.py                 # OS/shell/.venv/dep/tool readiness validator
│       ├── input_preflight.py               # PDF & DWG/DXF signature + converter preflight
│       ├── errors.py                        # Failure category constants & PipelineError
│       ├── telemetry.py                     # Lightweight timing & counter metrics
│       ├── subprocess_runner.py             # Safe shell=False subprocess helper
│       ├── convert_dwg.py                   # Cross-platform ODA File Converter integration
│       ├── resolve_request.py               # Cross-platform raw message path parser
│       ├── extract_inputs.py                # PDF text & foundation schedule extraction
│       ├── detail_readiness.py              # Pre-build readiness check + manual drawing brief
│       ├── layer_config.py                  # Enforces config.md layer standard & workflow flag
│       ├── repair_structural_dxf.py         # Structural DXF cleanup/repair helper
│       ├── request_pipeline.py              # End-to-end pipeline
│       └── update_existing_reinforcement.py # Builds & saves template-only REBAR_DETAIL_<member> block
├── tests/                                   # Cross-platform unittest suite (mocked OS/ODA)
└── .github/workflows/tests.yml              # Windows + Linux Python 3.12 CI test matrix
```

## Running Tests

```bash
# Linux
.venv/bin/python -m unittest discover -s tests -v
# or: uv run --no-sync python -m unittest discover -s tests -v
```

```powershell
# Windows (PowerShell)
.venv\Scripts\python.exe -m unittest discover -s tests -v
# or: uv run --no-sync python -m unittest discover -s tests -v
```

## Output Style, Layers & Safety Guarantees

- **`build_template = false` (default):** manual drawing brief only; drawing is never modified.
- **`build_template = true`:** pre-build readiness check runs first; missing required data stops execution (`status: "blocked_missing_data"`, `ok: false`). When complete, only the embedded `REBAR_DETAIL_<member>` block definition is added/updated (no INSERT created, modelspace handles untouched, original backed up under `.tmp/backups/`).
- **No fabricated values:** missing cover, spacing, column outline, top bars, levels, or BBS marks are flagged rather than invented.
- **Layer standard (`config.md`):** existing mapped layers are reused unchanged (property differences reported in `layer_warnings`); ad-hoc entity layers are never created.
- **Prompt-gated extras:** default output is diagram + real `DIMENSION` entities only. Optional notes/assumptions/subtitle require keywords such as `notes`, `assumptions`, `remarks`, `comments`, `wordings`, `verbose`, `explain`, `subtitle`; BBS table requires `BBS` / `bar bending schedule` / `bending schedule` / `bar schedule`; plan-only requires `plan only` / `no section`.

## Git Hygiene

`.gitignore` excludes `.tmp/`, Python caches/virtual environments, `.env` files, and CAD/PDF files (`*.dwg`, `*.dxf`, `*.pdf`, `*.bak`, `*.dwl`, `*.dwl2`, `*.sv$`) so client drawings and temporary conversions are not committed by mistake.
