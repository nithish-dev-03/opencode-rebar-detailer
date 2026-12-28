FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive \
    REBAR_ALLOW_SYSTEM_PYTHON=1 \
    ODA_FILE_CONVERTER=/opt/oda-file-converter/ODAFileConverter \
    XVFB_BIN=/usr/bin/Xvfb

# System dependencies:
# - poppler-utils: pdftotext / pdfinfo for layout-preserving PDF schedule extraction
# - xvfb + Qt6/XCB/OpenGL libs: headless runtime for ODA File Converter (DWG <-> DXF)
RUN apt-get update && apt-get install -y --no-install-recommends \
    poppler-utils \
    xvfb \
    libdbus-1-3 \
    libegl1 \
    libfontconfig1 \
    libfreetype6 \
    libgl1 \
    libglib2.0-0 \
    libopengl0 \
    libx11-6 \
    libx11-xcb1 \
    libxcb-cursor0 \
    libxcb-icccm4 \
    libxcb-image0 \
    libxcb-keysyms1 \
    libxcb-randr0 \
    libxcb-render-util0 \
    libxcb-shape0 \
    libxcb-xfixes0 \
    libxcb-xinerama0 \
    libxcb-xkb1 \
    libxcb1 \
    libxkbcommon-x11-0 \
    libxkbcommon0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml .python-version requirements.txt ./
RUN uv pip install --system --no-cache -r requirements.txt

COPY AGENTS.md config.md opencode.jsonc ./
COPY .opencode ./.opencode
COPY rebar_detailer ./rebar_detailer

RUN mkdir -p /app/.tmp/backups /app/.tmp/conversion /app/.tmp/requests

# Default workspace mount point for input PDFs and DXF/DWG drawings
VOLUME ["/data"]

ENTRYPOINT ["python3", "-m", "rebar_detailer"]
CMD ["run", "--help"]
