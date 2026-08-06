"""Outbound Outlook mail via Microsoft Graph sendMail."""
from typing import Any, Dict, List, Optional

from mcp_server.graph_client import GraphClient


class MailService:
    def __init__(self, graph: GraphClient) -> None:
        self.graph = graph

    async def send_html_mail(
        self,
        to_addresses: List[str],
        subject: str,
        html_body: str,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Send one HTML mail to one or more recipients.

        A single message addressed to everyone, rather than one per person:
        meeting attendees are already visible to each other on the invite, and
        it keeps the send to a single Graph call.
        """
        # Case-insensitive dedupe: Graph returns the same person with different
        # casing in an organizer record and an attendee entry, and addressing
        # one message to both spellings mails them twice.
        recipients: List[str] = []
        seen = set()
        for address in to_addresses or []:
            cleaned = (address or "").strip()
            if not cleaned or cleaned.lower() in seen:
                continue
            seen.add(cleaned.lower())
            recipients.append(cleaned)

        if not recipients:
            raise ValueError("send_html_mail requires at least one recipient")

        payload: Dict[str, Any] = {
            "message": {
                "subject": subject,
                "body": {"contentType": "HTML", "content": html_body},
                "toRecipients": [{"emailAddress": {"address": a}} for a in recipients],
            },
            "saveToSentItems": "true",
        }
        if attachments:
            payload["message"]["attachments"] = attachments

        status = await self.graph.post("/sendMail", payload)
        return {
            "sent": True,
            "to": recipients,
            "recipientCount": len(recipients),
            "subject": subject,
            "attachmentCount": len(attachments or []),
            "status": status,
        }
