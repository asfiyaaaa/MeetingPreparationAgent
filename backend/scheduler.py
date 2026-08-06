"""Background scheduler: emails the organizer a briefing before each meeting.

Polls the calendar on a fixed interval and sends a reminder once a meeting
falls inside the lead window. This is the only code path that sends mail —
generating a briefing from the dashboard never does, so the two cannot double
up on the same meeting.

Times are handled in UTC end to end. The MCP server returns startUtc precisely
so this comparison never depends on the container's local timezone.
"""
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.agent.orchestrator import MeetingPrepOrchestrator
from backend.config import (
    REMINDER_EXCLUDE_ORGANIZER,
    REMINDER_LEAD_MINUTES,
    REMINDER_ORGANIZED_BY_ME_ONLY,
    REMINDER_POLL_SECONDS,
    REMINDER_STATE_FILE,
    REMINDERS_ENABLED,
)
from backend.mcp_client import MCPClient

logger = logging.getLogger("backend.scheduler")

# Keep sent-markers for a few days so a long-running process does not grow
# without bound, while still covering restarts and timezone edges.
STATE_RETENTION_DAYS = 7


class ReminderScheduler:
    def __init__(self, mcp: MCPClient) -> None:
        self.mcp = mcp
        self._task: Optional[asyncio.Task] = None
        self._sent: Dict[str, str] = {}
        self._state_path = Path(REMINDER_STATE_FILE)
        self.last_poll: Optional[str] = None
        self.last_error: Optional[str] = None
        self.sent_count = 0

    # ------------------------------------------------------------- lifecycle

    def start(self) -> None:
        if not REMINDERS_ENABLED:
            logger.info("Reminder scheduler disabled (REMINDERS_ENABLED=0)")
            return
        self._load_state()
        self._task = asyncio.create_task(self._loop())
        logger.info(
            "Reminder scheduler started: %d min before start, polling every %ds, "
            "organizer-only=%s",
            REMINDER_LEAD_MINUTES, REMINDER_POLL_SECONDS, REMINDER_ORGANIZED_BY_ME_ONLY,
        )

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None
        logger.info("Reminder scheduler stopped")

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def status(self) -> Dict[str, Any]:
        return {
            "enabled": REMINDERS_ENABLED,
            "running": self.running,
            "lead_minutes": REMINDER_LEAD_MINUTES,
            "poll_seconds": REMINDER_POLL_SECONDS,
            "organized_by_me_only": REMINDER_ORGANIZED_BY_ME_ONLY,
            "last_poll": self.last_poll,
            "last_error": self.last_error,
            "sent_this_run": self.sent_count,
            "tracked_meetings": len(self._sent),
        }

    # ------------------------------------------------------------------ loop

    async def _loop(self) -> None:
        # Let the MCP connection settle before the first calendar read.
        await asyncio.sleep(5)
        while True:
            try:
                await self._tick()
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A bad poll must never kill the scheduler; log and try again.
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("Reminder poll failed")
            await asyncio.sleep(REMINDER_POLL_SECONDS)

    async def _tick(self) -> None:
        now = datetime.now(timezone.utc)
        self.last_poll = now.isoformat(timespec="seconds")

        for meeting in await self._due_meetings(now):
            await self._send(meeting, now)

    async def _due_meetings(self, now: datetime) -> List[Dict[str, Any]]:
        """Meetings starting within the lead window that have not been sent.

        The window spans today and tomorrow in UTC so a meeting that falls on
        the next UTC day — normal for an IST evening — is still seen.
        """
        window_start = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
        window_end = (now + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")

        meetings = await self.mcp.call_tool(
            "get_meetings_for_reminders",
            start_time=window_start,
            end_time=window_end,
            organized_by_me_only=REMINDER_ORGANIZED_BY_ME_ONLY,
        )
        if not isinstance(meetings, list):
            return []

        due = []
        for meeting in meetings:
            key = meeting.get("id")
            start = _parse_utc(meeting.get("startUtc"))
            if not key or start is None or key in self._sent:
                continue

            seconds_out = (start - now).total_seconds()
            # Already started, or still too far away.
            if seconds_out <= 0 or seconds_out > REMINDER_LEAD_MINUTES * 60:
                continue

            recipients = _recipients(meeting)
            if not recipients:
                logger.warning(
                    "Meeting '%s' has nobody to notify; skipping", meeting.get("subject")
                )
                continue

            meeting["_minutes_until"] = max(1, round(seconds_out / 60))
            meeting["_recipients"] = recipients
            due.append(meeting)
        return due

    async def _send(self, meeting: Dict[str, Any], now: datetime) -> None:
        subject = meeting.get("subject") or "Untitled meeting"
        recipients = meeting["_recipients"]
        minutes = meeting["_minutes_until"]

        # Mark before sending. A duplicate email is worse than a missed one,
        # and a crash mid-send would otherwise retry on the next poll.
        self._sent[meeting["id"]] = now.isoformat(timespec="seconds")
        self._save_state()

        logger.info(
            "Reminder due for '%s' in %d min -> %d attendee(s): %s",
            subject, minutes, len(recipients), ", ".join(recipients),
        )
        try:
            orchestrator = await MeetingPrepOrchestrator.create(self.mcp)
            brief = await orchestrator.generate_meeting_brief(meeting, minutes)
            html = await orchestrator.render_reminder_email(subject, brief)

            await self.mcp.call_tool(
                "send_meeting_reminder",
                to_addresses=recipients,
                subject=f"Starting in {minutes} min: {subject}",
                html_body=html,
                event_id=meeting.get("id") or "",
            )
            self.sent_count += 1
            logger.info("Reminder sent for '%s' to %d attendee(s)", subject, len(recipients))
        except Exception:
            logger.exception("Failed to send reminder for '%s'", subject)

    # ----------------------------------------------------------------- state

    def _load_state(self) -> None:
        try:
            if self._state_path.exists():
                raw = json.loads(self._state_path.read_text(encoding="utf-8"))
                self._sent = {k: v for k, v in raw.items() if isinstance(v, str)}
                self._prune()
                logger.info("Loaded %d previously-sent reminder(s)", len(self._sent))
        except Exception:
            # Corrupt state must not stop the service; worst case is a re-send.
            logger.exception("Could not read reminder state at %s", self._state_path)
            self._sent = {}

    def _save_state(self) -> None:
        try:
            self._prune()
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(json.dumps(self._sent, indent=2), encoding="utf-8")
        except Exception:
            logger.exception("Could not write reminder state to %s", self._state_path)

    def _prune(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=STATE_RETENTION_DAYS)
        self._sent = {
            key: stamp
            for key, stamp in self._sent.items()
            if (_parse_utc(stamp) or datetime.now(timezone.utc)) >= cutoff
        }


def _recipients(meeting: Dict[str, Any]) -> List[str]:
    """Who receives the reminder: the organizer and every attendee.

    The organizer is added explicitly rather than left to turn up in the
    attendee list. Graph omits them from `attendees` on meetings called by
    someone else, so keying off that list alone silently drops the one person
    who owns the meeting — the exact case where the reminder matters most.

    People who declined are left out; they already said they are not coming.
    Set REMINDER_EXCLUDE_ORGANIZER=1 to send to attendees only.
    """
    organizer = (meeting.get("organizer") or "").strip()
    addresses: List[str] = []

    # Organizer first: they called the meeting, so they head the recipient list.
    if organizer and not REMINDER_EXCLUDE_ORGANIZER:
        addresses.append(organizer)

    for attendee in meeting.get("attendees") or []:
        email = (attendee.get("email") or "").strip()
        if not email:
            continue
        if (attendee.get("response") or "").lower() == "declined":
            continue
        if REMINDER_EXCLUDE_ORGANIZER and email.lower() == organizer.lower():
            continue
        addresses.append(email)

    # A solo booking has no attendees; still remind the organizer rather than
    # silently doing nothing. Also the fallback if the organizer was excluded
    # and every attendee declined.
    if not addresses and organizer:
        addresses.append(organizer)

    return _dedupe(addresses)


def _dedupe(addresses: List[str]) -> List[str]:
    """Preserve invite order while dropping repeats, ignoring case.

    Graph is not consistent about casing between the organizer record and the
    attendee list, so comparing raw strings would mail the organizer twice when
    they also appear as an attendee.
    """
    seen = set()
    unique: List[str] = []
    for address in addresses:
        key = address.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(address)
    return unique


def _parse_utc(value: Optional[str]) -> Optional[datetime]:
    """Parse a Graph or ISO timestamp into an aware UTC datetime.

    Graph returns naive strings like "2026-07-29T11:30:00.0000000"; without the
    timezone preference header those are UTC, so tag them as such.
    """
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    # Graph uses 7 fractional digits, more than fromisoformat accepts pre-3.11.
    if "." in text:
        head, _, tail = text.partition(".")
        digits = "".join(c for c in tail if c.isdigit())[:6]
        offset = tail[len(digits):] if len(tail) > len(digits) else ""
        offset = offset.lstrip("0123456789")
        text = f"{head}.{digits or '0'}{offset}"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
