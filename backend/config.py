"""Environment-driven settings shared by the backend process."""
import os
from typing import List

from dotenv import load_dotenv

load_dotenv()


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _list_env(name: str) -> List[str]:
    raw = os.getenv(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


# --- Where the MCP server is REACHED from this process --------------------
# This is a client-side target, not a bind address. Inside Docker the MCP
# server binds 0.0.0.0 but is reached by service name, so the two must never
# be derived from one another.
MCP_HOST = os.getenv("MCP_HOST", "127.0.0.1")
MCP_PORT = _int_env("MCP_PORT", 8100)
MCP_SSE_URL = os.getenv("MCP_SSE_URL", f"http://{MCP_HOST}:{MCP_PORT}/sse")

# --- Where this process binds ----------------------------------------------
# Defaults to loopback so a local dev run is not exposed to the network;
# containers override it with 0.0.0.0.
BACKEND_BIND_HOST = os.getenv("BACKEND_BIND_HOST", "127.0.0.1")
BACKEND_PORT = _int_env("BACKEND_PORT", 8000)

FRONTEND_PORT = _int_env("FRONTEND_PORT", 3000)

# --- CORS -------------------------------------------------------------------
# Only needed when the dashboard is served from a different origin. Behind the
# bundled nginx the dashboard and API share an origin and this list is unused.
CORS_ORIGINS = _list_env("CORS_ORIGINS") or [
    f"http://localhost:{FRONTEND_PORT}",
    f"http://127.0.0.1:{FRONTEND_PORT}",
]

# How long a single MCP tool call may take before the client gives up.
MCP_REQUEST_TIMEOUT = _int_env("MCP_REQUEST_TIMEOUT", 120)


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


# --- Automatic reminders ----------------------------------------------------
# A background scheduler emails the organizer a briefing shortly before each
# meeting starts. This is the only thing that sends mail — generating a
# briefing from the dashboard never does, so the two cannot double up.
REMINDERS_ENABLED = _bool_env("REMINDERS_ENABLED", True)

# How many minutes before a meeting starts the reminder goes out.
REMINDER_LEAD_MINUTES = _int_env("REMINDER_LEAD_MINUTES", 15)

# How often the scheduler re-reads the calendar. Must be well under the lead
# time or a meeting can slip past its send window between polls.
REMINDER_POLL_SECONDS = _int_env("REMINDER_POLL_SECONDS", 60)

# Restrict reminders to meetings the configured mailbox owner organized.
#
# Off by default: most meetings on a calendar are called by someone else, and
# with this on the agent stays silent through all of them — which reads as
# "the scheduler is broken" rather than "the filter is doing its job".
#
# Turning it on is the conservative choice, and worth it if the mailbox should
# only ever announce its owner's own meetings.
REMINDER_ORGANIZED_BY_ME_ONLY = _bool_env("REMINDER_ORGANIZED_BY_ME_ONLY", False)

# Reminders go to the organizer AND every attendee. The organizer is added
# explicitly, since Graph leaves them out of the attendee list on meetings
# called by someone else. Set this to 1 to send to attendees only.
REMINDER_EXCLUDE_ORGANIZER = _bool_env("REMINDER_EXCLUDE_ORGANIZER", False)

# Which meetings have already been reminded, so a restart does not re-send.
# In Docker this should live on a mounted volume.
REMINDER_STATE_FILE = os.getenv("REMINDER_STATE_FILE", "data/sent_reminders.json")
