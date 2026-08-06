"""Shared Microsoft Graph HTTP plumbing: auth, headers, base paths, session."""
import logging
import os
from typing import Any, List, Optional

import aiohttp
from msal import ConfidentialClientApplication

GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"

logger = logging.getLogger("mcp-server.graph")


class MicrosoftGraphAuth:
    """MSAL client-credentials wrapper with lazy credential loading and token caching."""

    def __init__(self) -> None:
        self.scopes: List[str] = ["https://graph.microsoft.com/.default"]
        self._app: Optional[ConfidentialClientApplication] = None

    def _ensure_initialized(self) -> None:
        if self._app is not None:
            return

        tenant_id = os.getenv("AZURE_TENANT_ID")
        client_id = os.getenv("AZURE_CLIENT_ID")
        client_secret = os.getenv("AZURE_CLIENT_SECRET")

        if not all([tenant_id, client_id, client_secret]):
            raise ValueError(
                "Missing Microsoft Entra ID credentials. Set AZURE_TENANT_ID, "
                "AZURE_CLIENT_ID and AZURE_CLIENT_SECRET in your .env file."
            )

        self._app = ConfidentialClientApplication(
            client_id=client_id,
            client_credential=client_secret,
            authority=f"https://login.microsoftonline.com/{tenant_id}",
        )

    def get_access_token(self) -> str:
        self._ensure_initialized()
        assert self._app is not None

        # MSAL caches tokens internally; acquire_token_for_client returns the
        # cached one until it is close to expiry.
        result = self._app.acquire_token_for_client(scopes=self.scopes)

        if "access_token" in result:
            return result["access_token"]
        raise RuntimeError(
            f"Microsoft Graph authentication failed: {result.get('error_description', 'unknown error')}"
        )


class GraphClient:
    """Owns the aiohttp session and turns Graph paths into JSON."""

    def __init__(self) -> None:
        self.auth = MicrosoftGraphAuth()
        self._session: Optional[aiohttp.ClientSession] = None
        # FastMCP runs its lifespan once per SSE connection, not once per
        # process, so the session is reference counted: the last client to
        # disconnect closes it, not the first.
        self._refcount = 0

    async def startup(self) -> None:
        self._refcount += 1
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
            logger.info("Opened shared Microsoft Graph HTTP session")
        logger.info("MCP client connected (%d active)", self._refcount)

    async def shutdown(self) -> None:
        self._refcount = max(0, self._refcount - 1)
        if self._refcount > 0:
            logger.info("MCP client disconnected (%d still active)", self._refcount)
            return
        if self._session is not None and not self._session.closed:
            await self._session.close()
            logger.info("Last MCP client disconnected; closed Graph HTTP session")
        self._session = None

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            # Tolerate a tool call arriving outside a tracked connection.
            self._session = aiohttp.ClientSession()
        return self._session

    def base_path(self) -> str:
        """App-only tokens have no `/me`, so a target mailbox must be configured."""
        target_user = os.getenv("AZURE_TARGET_USER")
        if target_user:
            return f"{GRAPH_BASE_URL}/users/{target_user}"
        return f"{GRAPH_BASE_URL}/me"

    def headers(self, with_timezone: bool = True) -> dict:
        """Request headers. Drop the timezone preference to get times in UTC.

        Graph renders event times in whatever timezone the Prefer header names,
        which is right for anything a human reads but useless for scheduling:
        comparing a mailbox-local wall clock against the server's clock breaks
        as soon as the two differ (a container runs UTC by default).
        """
        result = {
            "Authorization": f"Bearer {self.auth.get_access_token()}",
            "Content-Type": "application/json",
        }
        if with_timezone:
            tz = os.getenv("AZURE_OUTLOOK_TIMEZONE", "India Standard Time")
            result["Prefer"] = f'outlook.timezone="{tz}"'
        return result

    async def get(self, path: str, with_timezone: bool = True) -> Any:
        """GET a Graph path relative to the target mailbox. Raises on non-200."""
        url = f"{self.base_path()}{path}"
        async with self.session.get(url, headers=self.headers(with_timezone)) as resp:
            if resp.status != 200:
                body = await resp.text()
                raise GraphError(f"GET {path} failed [{resp.status}]: {body}")
            return await resp.json()

    async def get_root(self, path: str) -> Any:
        """GET a path relative to the Graph root rather than the target mailbox.

        Some resources (e.g. /chats/{id}/messages) are addressed globally by id
        instead of hanging off /users/{upn}.
        """
        url = f"{GRAPH_BASE_URL}{path}"
        async with self.session.get(url, headers=self.headers()) as resp:
            if resp.status != 200:
                body = await resp.text()
                raise GraphError(f"GET {path} failed [{resp.status}]: {body}")
            return await resp.json()

    async def post(self, path: str, payload: dict) -> int:
        url = f"{self.base_path()}{path}"
        async with self.session.post(url, headers=self.headers(), json=payload) as resp:
            if resp.status not in (200, 201, 202, 204):
                body = await resp.text()
                raise GraphError(f"POST {path} failed [{resp.status}]: {body}")
            return resp.status


class GraphError(RuntimeError):
    """Raised when Microsoft Graph returns a non-success status."""
