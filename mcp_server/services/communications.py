"""Outlook message and Teams chat search."""
import html
import logging
import re
from typing import Any, Dict, List

from mcp_server.graph_client import GraphClient, GraphError

logger = logging.getLogger("mcp-server.communications")

MAX_EMAILS = 5
MAX_CHATS_LISTED = 50
MAX_CHATS_READ = 6
MAX_MESSAGES_PER_CHAT = 25
MAX_CHAT_RESULTS = 10
SNIPPET_CHARS = 600

# Words too weak to identify a chat on their own.
STOPWORDS = {
    "a", "an", "and", "the", "for", "of", "to", "with", "on", "in", "at",
    "daily", "weekly", "monthly", "meeting", "call", "sync", "discussion",
    "catch", "up", "status", "update", "connect", "review", "session",
}

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


class CommunicationsService:
    def __init__(self, graph: GraphClient) -> None:
        self.graph = graph

    # ---------------------------------------------------------------- email

    async def search_recent_emails(self, query_string: str) -> List[Dict[str, Any]]:
        try:
            data = await self.graph.get(f'/messages?$search="{query_string}"&$top={MAX_EMAILS}')
        except GraphError as exc:
            # Not fatal to a briefing, but never fail silently — a swallowed
            # error here is indistinguishable from "the user has no email".
            logger.warning("Email search for %r failed: %s", query_string, exc)
            return []

        return [
            {
                "subject": msg.get("subject"),
                "from": msg.get("from", {}).get("emailAddress", {}).get("address"),
                "received": msg.get("receivedDateTime"),
                "bodyPreview": msg.get("bodyPreview"),
            }
            for msg in data.get("value", [])
        ]

    # ---------------------------------------------------------------- teams

    async def search_teams_chats(self, query_string: str) -> List[Dict[str, Any]]:
        """Find Teams conversations related to a topic.

        Graph offers no server-side search over chat messages with application
        permissions: `$expand=messages(...)` is rejected outright, and
        /search/query requires a region that app-only tokens do not carry.
        So chats are listed, ranked by how well their topic matches, and the
        best candidates are read directly.
        """
        terms = _terms(query_string)

        try:
            data = await self.graph.get(f"/chats?$top={MAX_CHATS_LISTED}")
        except GraphError as exc:
            logger.warning("Could not list Teams chats: %s", exc)
            return []

        chats = data.get("value", [])
        if not chats:
            return []

        ranked = sorted(
            ((_score_topic(chat.get("topic"), query_string, terms), chat) for chat in chats),
            key=lambda pair: pair[0],
            reverse=True,
        )

        # A meeting chat carries the meeting subject as its topic, so a topic
        # hit is a strong signal. Keep only the strongest tier: an exact subject
        # match must not drag in every other chat sharing one common word
        # ("Tech Org Connect" vs "Daily Tech Connect Discussion"). Without any
        # hit, fall back to scanning recent chats for the terms in message bodies.
        best_score = ranked[0][0]
        topic_hits = [chat for score, chat in ranked if score == best_score > 0][:MAX_CHATS_READ]
        candidates = topic_hits or [chat for _, chat in ranked[:MAX_CHATS_READ]]
        matched_by_topic = {chat.get("id") for chat in topic_hits}

        results: List[Dict[str, Any]] = []
        for chat in candidates:
            chat_id = chat.get("id")
            if not chat_id:
                continue

            messages = await self._read_messages(chat_id)
            keep_all = chat_id in matched_by_topic

            for message in messages:
                text = _plain_text(message.get("body", {}).get("content", ""))
                if not text:
                    continue
                if not keep_all and not _mentions(text, terms):
                    continue

                results.append(
                    {
                        "chatTopic": chat.get("topic") or chat.get("chatType"),
                        "chatType": chat.get("chatType"),
                        "sender": (message.get("from") or {}).get("user", {}).get("displayName")
                        or "Unknown",
                        "sent": message.get("createdDateTime"),
                        "content": text[:SNIPPET_CHARS],
                    }
                )

                if len(results) >= MAX_CHAT_RESULTS:
                    return results

        return results

    async def _read_messages(self, chat_id: str) -> List[Dict[str, Any]]:
        try:
            data = await self.graph.get_root(
                f"/chats/{chat_id}/messages?$top={MAX_MESSAGES_PER_CHAT}"
            )
        except GraphError as exc:
            logger.warning("Could not read messages for chat %s: %s", chat_id, exc)
            return []
        return data.get("value", [])


# -------------------------------------------------------------------- helpers


def _terms(query_string: str) -> List[str]:
    """Distinctive lowercase words from the query, filler removed."""
    words = re.findall(r"[a-z0-9]+", (query_string or "").lower())
    meaningful = [w for w in words if len(w) > 2 and w not in STOPWORDS]
    # If the caller passed nothing but filler, fall back to it rather than
    # matching everything.
    return meaningful or [w for w in words if len(w) > 2]


def _score_topic(topic: str | None, query_string: str, terms: List[str]) -> int:
    if not topic:
        return 0

    topic_lower = topic.lower()
    if query_string and query_string.lower().strip() in topic_lower:
        return 3
    if terms and all(term in topic_lower for term in terms):
        return 2
    if any(term in topic_lower for term in terms):
        return 1
    return 0


def _mentions(text: str, terms: List[str]) -> bool:
    lowered = text.lower()
    return any(term in lowered for term in terms)


def _plain_text(content: str) -> str:
    """Teams message bodies are HTML; reduce them to readable text.

    System events and attachment-only messages collapse to empty and are
    dropped by the caller.
    """
    if not content:
        return ""
    text = _TAG_RE.sub(" ", content)
    text = html.unescape(text)
    return _WS_RE.sub(" ", text).strip()
