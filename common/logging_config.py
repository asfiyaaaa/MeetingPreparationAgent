"""Central logging setup shared by all three tiers.

Every process — MCP server, backend API, frontend static server — calls
setup_logging() exactly once at startup, before anything else logs. Each gets:

  * console output on stdout, so `docker logs` and a terminal run both work
  * a rotating file at logs/<service>.log
  * a second rotating file at logs/<service>.error.log holding WARNING and above,
    so triage does not mean scrolling past thousands of healthy INFO lines
  * automatic redaction of credentials, applied to messages AND tracebacks

Each service writes its OWN files rather than sharing one. Three processes
rotating a single file corrupts it — on Windows the rename fails outright while
another process holds the handle, and on Linux the losers keep writing to the
unlinked inode and their logs vanish.

Only entry points call setup_logging(). Every other module keeps using plain
`logging.getLogger(__name__)` — those loggers propagate to the root configured
here, so they pick up the handlers and the redaction for free.

Configuration is entirely environment-driven; see .env.example for the vars.
"""
import logging
import logging.handlers
import os
import re
import sys
from pathlib import Path
from typing import List, Optional, Pattern, Tuple

_PROJECT_ROOT = Path(__file__).resolve().parents[1]

LOG_FORMAT = "%(asctime)s [%(levelname)-8s] %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

REDACTION = "***REDACTED***"

# Third-party loggers that carry useful detail at DEBUG and pure noise at INFO.
# Pinned to WARNING so an INFO run stays readable; LOG_LEVEL=DEBUG lifts them
# back to DEBUG, since at that point the noise is the point.
NOISY_LOGGERS = (
    "aiohttp.access",
    "aiohttp.client",
    "asyncio",
    "azure",
    "azure.core.pipeline.policies.http_logging_policy",
    "httpcore",
    "httpx",
    "mcp.server.sse",
    "msal",
    "openai",
    "semantic_kernel.connectors",
    "sse_starlette",
    "urllib3",
)

# An env var whose NAME matches this has its VALUE scrubbed from every log line.
# Catches AZURE_CLIENT_SECRET and AZURE_OPENAI_API_KEY without hardcoding them,
# and covers anything secret-shaped added later.
_SECRET_NAME_RE = re.compile(r"SECRET|PASSWORD|API_?KEY|TOKEN|CREDENTIAL|PWD", re.I)

# Below this length a value is too generic to redact safely — scrubbing an
# 4-character value would punch holes in unrelated text.
_MIN_SECRET_LENGTH = 8

# Shape-based patterns, for credentials that never passed through os.environ:
# tokens minted by MSAL at runtime, or secrets echoed back in an error body.
_PATTERNS: List[Tuple[Pattern[str], str]] = [
    # Authorization: Bearer <token>
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]{12,}=*", re.I), r"\1" + REDACTION),
    # Bare JWTs (Graph access tokens) wherever they appear.
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*"), REDACTION),
    # key=value / "key": "value" forms in URLs, JSON bodies and repr() output.
    (
        re.compile(
            r"((?:client_secret|api[-_]?key|password|access_token|refresh_token|"
            r"id_token|authorization)[\"']?\s*[:=]\s*[\"']?)([^\s\"',}&]{4,})",
            re.I,
        ),
        r"\1" + REDACTION,
    ),
]

# Built on first use rather than at import: .env is loaded by the caller, which
# may happen after this module is imported.
_env_secrets: Optional[List[str]] = None


def _secret_values() -> List[str]:
    global _env_secrets
    if _env_secrets is None:
        found = {
            value
            for name, value in os.environ.items()
            if _SECRET_NAME_RE.search(name)
            and value
            and len(value.strip()) >= _MIN_SECRET_LENGTH
        }
        # Longest first, so a secret containing another as a substring is not
        # partially replaced and left recognisable.
        _env_secrets = sorted(found, key=len, reverse=True)
    return _env_secrets


def redact(text: str) -> str:
    """Strip credentials out of a log line.

    Two passes: literal values read from the environment (exact, and the only
    thing that reliably catches a secret logged on its own with no surrounding
    key name), then shape-based patterns for runtime-minted tokens.
    """
    if not text:
        return text

    for secret in _secret_values():
        if secret in text:
            text = text.replace(secret, REDACTION)

    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)

    return text


class RedactingFormatter(logging.Formatter):
    """Formatter that scrubs credentials from the fully rendered line.

    Redaction lives here rather than in a logging.Filter because a filter only
    sees record.msg — by then the traceback has not been rendered yet. Graph 401
    bodies and MSAL stack traces are exactly where a secret would surface, so
    the exception text is the part that most needs covering.
    """

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def _resolve_log_dir() -> Path:
    raw = os.getenv("LOG_DIR")
    return Path(raw) if raw else _PROJECT_ROOT / "logs"


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


def _add_file_handlers(root: logging.Logger, service: str, level: int) -> Optional[Path]:
    """Attach the rotating handlers. Returns the log directory, or None if unusable."""
    log_dir = _resolve_log_dir()
    max_bytes = _int_env("LOG_MAX_BYTES", 5 * 1024 * 1024)
    backups = _int_env("LOG_BACKUP_COUNT", 5)

    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        # A read-only filesystem must not stop the service from starting; the
        # console handler is already attached and keeps everything visible.
        root.warning("Log directory %s unusable (%s); logging to console only", log_dir, exc)
        return None

    def _rotating(filename: str, handler_level: int) -> logging.Handler:
        handler = logging.handlers.RotatingFileHandler(
            log_dir / filename,
            maxBytes=max_bytes,
            backupCount=backups,
            # Explicit UTF-8: Windows defaults to cp1252, which raises
            # UnicodeEncodeError on the em-dashes and non-ASCII names that come
            # back from Graph in meeting subjects and attendee lists.
            encoding="utf-8",
        )
        handler.setLevel(handler_level)
        handler.setFormatter(RedactingFormatter(LOG_FORMAT, DATE_FORMAT))
        return handler

    try:
        root.addHandler(_rotating(f"{service}.log", level))
        root.addHandler(_rotating(f"{service}.error.log", logging.WARNING))
    except OSError as exc:
        root.warning("Could not open log files in %s (%s); logging to console only", log_dir, exc)
        return None

    return log_dir


def setup_logging(service: str) -> logging.Logger:
    """Configure logging for this process and return the service's own logger.

    Safe to call more than once: existing handlers are removed first, so a
    reload or a second entry point does not produce duplicated lines.

    `service` names both the returned logger and its files, e.g. "backend"
    writes logs/backend.log and logs/backend.error.log.
    """
    level_name = os.getenv("LOG_LEVEL", "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)
    if not isinstance(level, int):
        level = logging.INFO

    root = logging.getLogger()
    root.setLevel(level)
    for existing in list(root.handlers):
        root.removeHandler(existing)
        # Release the file descriptor; a stale handler on a rotated file leaks.
        if isinstance(existing, logging.FileHandler):
            existing.close()

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(level)
    console.setFormatter(RedactingFormatter(LOG_FORMAT, DATE_FORMAT))
    root.addHandler(console)

    log_dir = _add_file_handlers(root, service, level) if _bool_env("LOG_TO_FILE", True) else None

    # Quiet the noisy dependencies unless the operator explicitly asked for
    # DEBUG, in which case their detail is what they came for.
    dependency_level = logging.DEBUG if level <= logging.DEBUG else logging.WARNING
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(dependency_level)

    logger = logging.getLogger(service)
    if log_dir is not None:
        logger.info("Logging at %s to console and %s", level_name, log_dir / f"{service}.log")
    else:
        logger.info("Logging at %s to console only", level_name)
    return logger
