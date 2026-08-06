# syntax=docker/dockerfile:1
#
# Multi-stage build for the two Python tiers.
#   docker build --target mcp-server -t meetingprep-mcp .
#   docker build --target backend    -t meetingprep-api .
#
# Python is pinned to 3.12: Semantic Kernel 1.44 is only tested through 3.12,
# and on 3.13+ its MCP plugin fails inside a background task whose exception is
# never retrieved — the symptom is a silent hang at startup, not an error.

# --------------------------------------------------------------------------- base
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Unprivileged runtime user, created once and shared by both final stages.
RUN useradd --create-home --uid 10001 appuser

# WORKDIR is created root-owned, so appuser could not create logs/ at runtime.
# Make it up front and hand it over. Also the mount point for the logs volume:
# a named volume inherits the ownership of the directory it covers, so this
# chown is what keeps the volume writable too.
RUN mkdir -p /app/logs && chown appuser:appuser /app/logs


# ----------------------------------------------------------------- mcp-server
FROM base AS mcp-server

COPY requirements-mcp.txt .
RUN pip install -r requirements-mcp.txt

COPY common/ ./common/
COPY mcp_server/ ./mcp_server/

USER appuser

ENV MCP_BIND_HOST=0.0.0.0 \
    MCP_PORT=8100

EXPOSE 8100

# Liveness: the SSE endpoint streams forever, so probe the TCP socket instead
# of issuing a request that would never complete.
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=5 \
    CMD python -c "import socket,os,sys; s=socket.create_connection(('127.0.0.1', int(os.environ['MCP_PORT'])), 3); s.close()" || exit 1

CMD ["python", "-m", "mcp_server.server"]


# -------------------------------------------------------------------- backend
FROM base AS backend

COPY requirements-backend.txt .
RUN pip install -r requirements-backend.txt

COPY common/ ./common/
COPY backend/ ./backend/

USER appuser

ENV BACKEND_BIND_HOST=0.0.0.0 \
    BACKEND_PORT=8000

EXPOSE 8000

HEALTHCHECK --interval=20s --timeout=10s --start-period=25s --retries=5 \
    CMD python -c "import urllib.request,os,sys; r=urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ['BACKEND_PORT'], timeout=8); sys.exit(0 if r.status==200 else 1)" || exit 1

CMD ["python", "-m", "backend.app"]
