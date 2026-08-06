"""Calendar events, attendees and event attachments."""
from typing import Any, Dict, List

from mcp_server.graph_client import GraphClient

MAX_EVENTS = 50


def _address(person: Dict[str, Any] | None) -> str | None:
    return ((person or {}).get("emailAddress") or {}).get("address")


def _display_name(person: Dict[str, Any] | None) -> str | None:
    return ((person or {}).get("emailAddress") or {}).get("name")


def _attendee(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Real display name alongside the address.

    Returning only the address invites the model to invent a surname from the
    local part — "saiakhil.p@" became "Saiakhil Perla" instead of the actual
    "Sai Akhil P". Graph already supplies the true name, so pass it through.
    """
    return {
        "name": _display_name(entry),
        "email": _address(entry),
        "type": entry.get("type"),
        "response": (entry.get("status") or {}).get("response"),
    }


def _join_url(event: Dict[str, Any]) -> str | None:
    """The one-click join link for an online meeting, if the event has one.

    Teams events carry it under onlineMeeting.joinUrl. onlineMeetingUrl is the
    deprecated Skype-era field and is usually null, so it is only a fallback.
    """
    online = event.get("onlineMeeting") or {}
    return online.get("joinUrl") or event.get("onlineMeetingUrl")


def _local(timestamp: str) -> str:
    """Drop a trailing 'Z' so Graph reads the bound in the mailbox's timezone.

    calendarView interprets naive bounds using the Prefer: outlook.timezone
    header. Keeping the 'Z' would anchor the window to UTC, which shifts the
    day boundary by the UTC offset and drops early or late meetings.
    """
    return timestamp.rstrip("Z")


class CalendarService:
    def __init__(self, graph: GraphClient) -> None:
        self.graph = graph

    async def get_upcoming_meetings(self, start_time: str, end_time: str) -> List[Dict[str, Any]]:
        """List every meeting in a window, recurring occurrences included.

        Uses /calendarView, not /events. A filtered /events query returns only
        single instances and series *masters* — a master's start is the date the
        series began, so a daily recurring meeting never matches "today" and
        silently disappears from the briefing.
        """
        path = (
            f"/calendarView?startDateTime={_local(start_time)}"
            f"&endDateTime={_local(end_time)}"
            f"&$orderby=start/dateTime&$top={MAX_EVENTS}"
        )
        data = await self.graph.get(path)
        return [
            {
                "id": event.get("id"),
                "subject": event.get("subject"),
                "start": f"{event.get('start', {}).get('dateTime')} ({event.get('start', {}).get('timeZone')})",
                "end": f"{event.get('end', {}).get('dateTime')} ({event.get('end', {}).get('timeZone')})",
                # Kept as a bare address: the reminder dispatcher passes this
                # straight to sendMail as the recipient.
                "organizer": _address(event.get("organizer")),
                "organizerName": _display_name(event.get("organizer")),
                "attendees": [_attendee(attn) for attn in event.get("attendees", [])],
                "isOnlineMeeting": event.get("isOnlineMeeting", False),
                "joinUrl": _join_url(event),
                "location": (event.get("location") or {}).get("displayName"),
                "webLink": event.get("webLink"),
                "recurrence": event.get("type", "singleInstance"),
                "hasAttachments": event.get("hasAttachments", False),
            }
            for event in data.get("value", [])
        ]

    async def get_meetings_for_reminders(
        self, start_time: str, end_time: str, organized_by_me_only: bool = False
    ) -> List[Dict[str, Any]]:
        """Minimal, UTC-stamped meeting list for scheduling reminders.

        Deliberately asks Graph for UTC rather than mailbox-local time: a
        scheduler has to compare against the machine clock, and a container
        runs UTC while the mailbox may be in any zone.
        """
        path = (
            f"/calendarView?startDateTime={_local(start_time)}"
            f"&endDateTime={_local(end_time)}"
            f"&$orderby=start/dateTime&$top={MAX_EVENTS}"
        )
        data = await self.graph.get(path, with_timezone=False)

        meetings = []
        for event in data.get("value", []):
            # isOrganizer reflects the mailbox this query ran against, so it
            # answers "did the configured user call this meeting".
            if organized_by_me_only and not event.get("isOrganizer", False):
                continue
            if event.get("isCancelled", False):
                continue

            meetings.append(
                {
                    "id": event.get("id"),
                    "subject": event.get("subject"),
                    "startUtc": (event.get("start") or {}).get("dateTime"),
                    "endUtc": (event.get("end") or {}).get("dateTime"),
                    "organizer": _address(event.get("organizer")),
                    "organizerName": _display_name(event.get("organizer")),
                    "isOrganizer": event.get("isOrganizer", False),
                    "attendees": [_attendee(a) for a in event.get("attendees", [])],
                    "joinUrl": _join_url(event),
                    "location": (event.get("location") or {}).get("displayName"),
                    "hasAttachments": event.get("hasAttachments", False),
                }
            )
        return meetings

    async def get_meeting_details(self, event_id: str) -> Dict[str, Any]:
        event = await self.graph.get(f"/events/{event_id}")
        return {
            "id": event.get("id"),
            "subject": event.get("subject"),
            "bodyPreview": event.get("bodyPreview"),
            "organizer": _address(event.get("organizer")),
            "organizerName": _display_name(event.get("organizer")),
            "attendees": [_attendee(attn) for attn in event.get("attendees", [])],
            "isOnlineMeeting": event.get("isOnlineMeeting", False),
            "joinUrl": _join_url(event),
            "location": (event.get("location") or {}).get("displayName"),
            "webLink": event.get("webLink"),
        }

    async def get_event_attachments(self, event_id: str) -> List[Dict[str, Any]]:
        """Attachment metadata only. Raw bytes never leave this process — see
        `fetch_attachments_for_send`, which is used exclusively by the mail service."""
        raw = await self._fetch_raw_attachments(event_id)
        return [
            {
                "id": att.get("id"),
                "name": att.get("name"),
                "contentType": att.get("contentType"),
                "size": att.get("size"),
                "isInline": att.get("isInline", False),
            }
            for att in raw
        ]

    async def fetch_attachments_for_send(self, event_id: str) -> List[Dict[str, Any]]:
        """Graph `fileAttachment` payloads, ready to embed in a sendMail request."""
        attachments = []
        for att in await self._fetch_raw_attachments(event_id):
            content_bytes = att.get("contentBytes")
            if not content_bytes or not att.get("name"):
                continue
            attachments.append(
                {
                    "@odata.type": "#microsoft.graph.fileAttachment",
                    "name": att["name"],
                    "contentType": att.get("contentType") or "application/octet-stream",
                    "contentBytes": content_bytes,
                }
            )
        return attachments

    async def _fetch_raw_attachments(self, event_id: str) -> List[Dict[str, Any]]:
        event = await self.graph.get(
            f"/events/{event_id}?$select=id,hasAttachments&$expand=attachments"
        )
        return event.get("attachments", [])
