"""Static file server for the dashboard.

Runs as its own process on FRONTEND_PORT (default 3000). It serves files only —
all data comes from the backend API on its own port, via CORS.

    python frontend/serve.py       (or: python -m frontend.serve)
"""
import os
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Running a file directly puts that file's own folder on sys.path, not the
# project root, so `import common...` below would fail with ModuleNotFoundError.
# Add the root ourselves. Harmless under -m, where the root is already present.
_PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from dotenv import load_dotenv

from common.logging_config import setup_logging

load_dotenv()

FRONTEND_DIR = Path(__file__).resolve().parent

logger = setup_logging("frontend")


class DashboardHandler(SimpleHTTPRequestHandler):
    def end_headers(self) -> None:
        # A dev dashboard should never serve a stale bundle.
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt: str, *args) -> None:
        logger.info(fmt % args)


def main() -> None:
    # Bind address. Containers use nginx instead of this server; this stays on
    # loopback so a local dev run is not exposed to the network.
    host = os.getenv("FRONTEND_BIND_HOST", "127.0.0.1")
    try:
        port = int(os.getenv("FRONTEND_PORT", "3000"))
    except ValueError:
        port = 3000

    if not (FRONTEND_DIR / "index.html").exists():
        logger.error("index.html not found in %s", FRONTEND_DIR)
        sys.exit(1)

    handler = partial(DashboardHandler, directory=str(FRONTEND_DIR))
    server = ThreadingHTTPServer((host, port), handler)

    logger.info("Dashboard serving %s at http://%s:%s", FRONTEND_DIR.name, host, port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down dashboard server...")
        server.shutdown()


if __name__ == "__main__":
    main()
