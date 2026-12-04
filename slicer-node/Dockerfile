FROM python:3.13-slim

ARG INSTALL_ORCASLICER=true
ARG ORCASLICER_VERSION=latest

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ORCA_CLI_PATH=/usr/local/bin/orca-slicer-headless \
    SLICER_NODE_PORT=8090

# System packages:
# - xvfb + GTK/GL/WebKitGTK/GStreamer/NSS/Wayland/X11 libs required by OrcaSlicer Ubuntu 24.04 AppImage on Debian Trixie
# - curl/ca-certificates for healthchecks & OrcaSlicer download
RUN apt-get update && apt-get install -y --no-install-recommends \
    xvfb \
    xauth \
    ca-certificates \
    curl \
    libgl1 \
    libopengl0 \
    libegl1 \
    libglx-mesa0 \
    libglib2.0-0 \
    libgtk-3-0 \
    libwebkit2gtk-4.1-0 \
    libjavascriptcoregtk-4.1-0 \
    libgstreamer1.0-0 \
    libgstreamer-plugins-base1.0-0 \
    libsecret-1-0 \
    libcurl4t64 \
    libwayland-client0 \
    libwayland-egl1 \
    libnss3 \
    libnspr4 \
    libxkbcommon0 \
    libxkbcommon-x11-0 \
    libxcomposite1 \
    libxdamage1 \
    libxfixes3 \
    libxrandr2 \
    libxi6 \
    libxtst6 \
    libasound2t64 \
    libdbus-1-3 \
    libfontconfig1 \
    libfreetype6 \
    libnss-mdns \
    && sed -i 's/^hosts:.*/hosts:          files mdns4_minimal dns/' /etc/nsswitch.conf \
    && rm -rf /var/lib/apt/lists/*

# ---------------------------------------------------------------------------
# Automatic OrcaSlicer CLI installation (extracted AppImage, no FUSE needed):
# Downloads the official Linux x86_64/aarch64 AppImage from OrcaSlicer
# releases during image build and extracts it to /opt/orcaslicer-builtin so
# /opt/orcaslicer remains a clean optional host mount override.
# Set --build-arg INSTALL_ORCASLICER=false to skip.
# ---------------------------------------------------------------------------
COPY backend/scripts/install_orcaslicer.py /tmp/install_orcaslicer.py
RUN if [ "$INSTALL_ORCASLICER" = "true" ] && ( [ "$(uname -m)" = "x86_64" ] || [ "$(uname -m)" = "aarch64" ] ); then \
      ORCASLICER_VERSION="$ORCASLICER_VERSION" python3 /tmp/install_orcaslicer.py; \
    else \
      mkdir -p /opt/orcaslicer-builtin /opt/orcaslicer; \
    fi && rm -f /tmp/install_orcaslicer.py

RUN printf '%s\n' \
    '#!/bin/sh' \
    'if [ -z "${HOME:-}" ] || [ ! -w "$HOME" ]; then' \
    '  export HOME=/tmp' \
    'fi' \
    'if [ -x /opt/orcaslicer/AppRun ]; then' \
    '  exec xvfb-run -a -s "-screen 0 1280x1024x24" /opt/orcaslicer/AppRun "$@"' \
    'elif [ -x /opt/orcaslicer/bin/orca-slicer ]; then' \
    '  exec xvfb-run -a -s "-screen 0 1280x1024x24" /opt/orcaslicer/bin/orca-slicer "$@"' \
    'elif [ -x /opt/orcaslicer-builtin/AppRun ]; then' \
    '  exec xvfb-run -a -s "-screen 0 1280x1024x24" /opt/orcaslicer-builtin/AppRun "$@"' \
    'elif [ -x /opt/orcaslicer-builtin/bin/orca-slicer ]; then' \
    '  exec xvfb-run -a -s "-screen 0 1280x1024x24" /opt/orcaslicer-builtin/bin/orca-slicer "$@"' \
    'else' \
    '  echo "OrcaSlicer not installed at /opt/orcaslicer or /opt/orcaslicer-builtin" >&2' \
    '  exit 127' \
    'fi' \
    > /usr/local/bin/orca-slicer-headless && chmod +x /usr/local/bin/orca-slicer-headless

WORKDIR /app/slicer-node

COPY LICENSE THIRD_PARTY_LICENSES.md /app/
COPY slicer-node/pyproject.toml /app/slicer-node/pyproject.toml
COPY slicer-node/app /app/slicer-node/app

# Verify baked OrcaSlicer binary & shared libs cleanly at build time
RUN if [ "$INSTALL_ORCASLICER" = "true" ] && ( [ "$(uname -m)" = "x86_64" ] || [ "$(uname -m)" = "aarch64" ] ); then \
    /usr/local/bin/orca-slicer-headless --help >/dev/null; \
    fi

# Install slicer-node package
RUN pip install --upgrade pip && \
    pip install .

RUN groupadd --system slicernode && \
    useradd --system --gid slicernode --create-home --home-dir /home/slicernode --shell /usr/sbin/nologin slicernode && \
    mkdir -p /opt/orcaslicer /var/lib/slicer-node && \
    chown -R slicernode:slicernode /app/slicer-node /var/lib/slicer-node

EXPOSE 8090

HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8090/health || exit 1

USER slicernode

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8090"]
