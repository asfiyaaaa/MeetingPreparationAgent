"""Meeting Prep MCP server — exposes Microsoft Graph as MCP tools over SSE.

Runs as its own process on MCP_PORT (default 8100). Every Microsoft Graph
credential and API call lives here; the backend talks to it only through the
MCP protocol.

    python mcp_server/server.py       (or: python -m mcp_server.server)
"""
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List

# Running a file directly puts that file's own folder on sys.path, not the
# project root, so `import mcp_server...` below would fail with
# ModuleNotFoundError. Add the root ourselves. Harmless under -m, where the
# root is already present.
_PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

from mcp_server.graph_client import GraphClient
from mcp_server.services.calendar import CalendarService
from mcp_server.services.communications import CommunicationsService
from mcp_server.services.documents import DocumentsService
from mcp_server.services.mail import MailService

from common.logging_config import setup_logging

load_dotenv()

# Must run before FastMCP is constructed below: FastMCP's __init__ calls
# logging.basicConfig to install a Rich handler, and basicConfig is a no-op once
# the root logger already has handlers. Configuring first therefore keeps our
# formatting and, more importantly, our credential redaction.
logger = setup_logging("mcp-server")

graph = GraphClient()
calendar = CalendarService(graph)
comms = CommunicationsService(graph)
docs = DocumentsService(graph)
mail = MailService(graph)


@asynccontextmanager
async def lifespan(_server: FastMCP) -> AsyncIterator[None]:
    # FastMCP runs this once per SSE connection, so GraphClient reference
    # counts the shared session rather than opening one per client.
    await graph.startup()
    try:
        yield
    finally:
        await graph.shutdown()


mcp = FastMCP(
    name="meeting-prep-mcp",
    instructions="Microsoft 365 tools for compiling executive meeting briefings.",
    # Bind address only. MCP_HOST is where *clients* reach this server and must
    # stay separate: in Docker this binds 0.0.0.0 while clients dial the
    # service name. Defaults to loopback so a local run stays off the network.
    host=os.getenv("MCP_BIND_HOST", "127.0.0.1"),
    port=int(os.getenv("MCP_PORT", "8100")),
    lifespan=lifespan,
)


@mcp.tool()
async def get_upcoming_meetings(start_time: str, end_time: str) -> List[Dict[str, Any]]:
    """Fetch every calendar event in a window, recurring meetings included.

    Each event carries a joinUrl for online meetings (the Teams one-click join
    link), plus location and webLink, so no extra call is needed to tell the
    user how to join.

    Bounds are read in the mailbox's own timezone, so pass local wall-clock
    times without a trailing "Z".

    Args:
        start_time: Window start, e.g. "2026-07-28T00:00:00".
        end_time: Window end, e.g. "2026-07-28T23:59:59".
    """
    return await calendar.get_upcoming_meetings(start_time, end_time)


@mcp.tool()
async def get_meetings_for_reminders(
    start_time: str,
    end_time: str,
    organized_by_me_only: bool = False,
) -> List[Dict[str, Any]]:
    """List meetings with UTC timestamps, for scheduling automated reminders.

    Unlike get_upcoming_meetings, times come back in UTC (startUtc/endUtc) so a
    scheduler can compare them against the machine clock without guessing at
    timezones. Cancelled events are dropped.

    Args:
        start_time: Window start, e.g. "2026-07-29T00:00:00".
        end_time: Window end, e.g. "2026-07-29T23:59:59".
        organized_by_me_only: Keep only meetings the configured mailbox owner
            organized. False (the default) returns every meeting on the
            calendar, including those called by other people.
    """
    return await calendar.get_meetings_for_reminders(start_time, end_time, organized_by_me_only)


@mcp.tool()
async def get_meeting_details(event_id: str) -> Dict[str, Any]:
    """Retrieve the full body, organizer and attendee list for one calendar event.

    Args:
        event_id: The calendar event id returned by get_upcoming_meetings.
    """
    return await calendar.get_meeting_details(event_id)


@mcp.tool()
async def get_event_attachments(event_id: str) -> List[Dict[str, Any]]:
    """List attachment metadata (name, type, size) for a calendar event.

    Only call this when the event reported hasAttachments=true. File bytes are
    never returned — use send_meeting_reminder to deliver the actual files.

    Args:
        event_id: The calendar event id returned by get_upcoming_meetings.
    """
    return await calendar.get_event_attachments(event_id)


@mcp.tool()
async def search_recent_emails(query_string: str) -> List[Dict[str, Any]]:
    """Search the mailbox for recent emails matching a keyword phrase.

    Args:
        query_string: Keywords to search for, typically a meeting subject.
    """
    return await comms.search_recent_emails(query_string)


@mcp.tool()
async def search_teams_chats(query_string: str) -> List[Dict[str, Any]]:
    """Search Microsoft Teams conversations related to a topic.

    Matches chat topics first — a Teams meeting chat is named after the meeting,
    so passing the meeting subject finds that meeting's own thread — then falls
    back to scanning recent chats for the keywords.

    Args:
        query_string: Keywords to search for, typically the meeting subject.
    """
    return await comms.search_teams_chats(query_string)


@mcp.tool()
async def search_onedrive_files(query: str) -> List[Dict[str, Any]]:
    """Find OneDrive files whose name or content matches specific project keywords.

    Args:
        query: Distinctive project or topic keywords. Avoid generic words.
    """
    return await docs.search_onedrive_files(query)


@mcp.tool()
async def get_file_content(file_id: str) -> Dict[str, Any]:
    """Extract plain text from a OneDrive file, truncated to 4000 characters.

    Args:
        file_id: The drive item id returned by search_onedrive_files.
    """
    return await docs.get_file_content(file_id)


@mcp.tool()
async def send_meeting_reminder(
    to_addresses: List[str],
    subject: str,
    html_body: str,
    event_id: str = "",
) -> Dict[str, Any]:
    """Email a formatted HTML meeting briefing to one or more recipients.

    Sends a single message addressed to everyone listed. When event_id is
    supplied, that event's attachments are fetched and attached automatically.

    Args:
        to_addresses: Recipient email addresses, normally the meeting attendees.
        subject: Subject line for the reminder email.
        html_body: Complete HTML body of the email.
        event_id: Optional calendar event id whose attachments should be included.
    """
    attachments: List[Dict[str, Any]] = []
    if event_id:
        try:
            attachments = await calendar.fetch_attachments_for_send(event_id)
        except Exception:
            logger.exception("Could not load attachments for event %s; sending without them", event_id)

    result = await mail.send_html_mail(to_addresses, subject, html_body, attachments)
    logger.info(
        "Reminder sent to %d recipient(s): %s (%d attachments)",
        result["recipientCount"], ", ".join(result["to"]), len(attachments),
    )
    return result


if __name__ == "__main__":
    logger.info(
        "Meeting Prep MCP server listening on http://%s:%s/sse (SSE transport)",
        mcp.settings.host,
        mcp.settings.port,
    )
    mcp.run(transport="sse")
