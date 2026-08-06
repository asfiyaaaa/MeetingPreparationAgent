"""Semantic Kernel orchestration over MCP-provided tools."""
import logging
import os
from typing import Any, Dict

from semantic_kernel import Kernel
from semantic_kernel.connectors.ai.function_choice_behavior import FunctionChoiceBehavior
from semantic_kernel.connectors.ai.open_ai import (
    AzureChatCompletion,
    OpenAIChatCompletion,
    OpenAIChatPromptExecutionSettings,
)

from backend.agent.kernel_tools import PLUGIN_NAME, build_kernel_functions
from backend.agent.prompts import (
    REMINDER_EMAIL_TEMPLATE,
    SINGLE_MEETING_TEMPLATE,
    SYSTEM_INSTRUCTIONS,
)
from backend.mcp_client import MCPClient

logger = logging.getLogger("backend.orchestrator")

SERVICE_ID = "agent_chat"


class MeetingPrepOrchestrator:
    """Wires an MCP plugin into a kernel and runs the briefing workflow."""

    def __init__(self, kernel: Kernel) -> None:
        self.kernel = kernel

    @classmethod
    async def create(cls, mcp_client: MCPClient) -> "MeetingPrepOrchestrator":
        kernel = Kernel()
        kernel.add_service(_build_chat_service())

        # Tools are discovered live from the MCP server, not hard-coded here.
        await mcp_client.connect()
        for func in build_kernel_functions(mcp_client):
            kernel.add_function(plugin_name=PLUGIN_NAME, function=func)

        return cls(kernel)

    async def generate_briefing(self, intent_prompt: str) -> str:
        """Run the agentic loop, letting the model call MCP tools as it needs them."""
        settings = OpenAIChatPromptExecutionSettings(service_id=SERVICE_ID)
        settings.function_choice_behavior = FunctionChoiceBehavior.Auto(
            filters={"excluded_functions": ["send_meeting_reminder"]}
        )

        result = await self.kernel.invoke_prompt(
            prompt=f"{SYSTEM_INSTRUCTIONS}\n\nTask: {intent_prompt}",
            settings=settings,
        )
        return str(result)

    async def generate_meeting_brief(self, meeting: Dict[str, Any], minutes_until: int) -> str:
        """Research a single meeting, rather than re-running the whole day."""
        settings = OpenAIChatPromptExecutionSettings(service_id=SERVICE_ID)
        settings.function_choice_behavior = FunctionChoiceBehavior.Auto(
            filters={"excluded_functions": ["send_meeting_reminder"]}
        )

        task = SINGLE_MEETING_TEMPLATE.format(
            subject=meeting.get("subject") or "Untitled meeting",
            event_id=meeting.get("id") or "",
            start=meeting.get("startUtc") or "",
            minutes=minutes_until,
            organizer_name=meeting.get("organizerName") or "",
            organizer=meeting.get("organizer") or "",
            location=meeting.get("location") or "Not specified",
            join_url=meeting.get("joinUrl") or "None",
            has_attachments=meeting.get("hasAttachments", False),
        )

        result = await self.kernel.invoke_prompt(
            prompt=f"{SYSTEM_INSTRUCTIONS}\n\nTask: {task}",
            settings=settings,
        )
        return str(result)

    async def render_reminder_email(self, meeting_subject: str, final_brief: str) -> str:
        """Turn the shared briefing into an HTML email body for one meeting."""
        settings = OpenAIChatPromptExecutionSettings(service_id=SERVICE_ID)
        # Pure formatting step — no tools.
        settings.function_choice_behavior = FunctionChoiceBehavior.NoneInvoke()

        result = await self.kernel.invoke_prompt(
            prompt=REMINDER_EMAIL_TEMPLATE.format(
                final_brief=final_brief, meeting_subject=meeting_subject
            ),
            settings=settings,
        )
        return _strip_code_fences(str(result))


def _build_chat_service():
    """Prefer plain OpenAI when OPENAI_API_KEY is set, otherwise Azure OpenAI."""
    openai_key = os.getenv("OPENAI_API_KEY")
    if openai_key:
        return OpenAIChatCompletion(
            service_id=SERVICE_ID,
            ai_model_id=os.getenv("OPENAI_CHAT_MODEL_ID", "gpt-4o"),
            api_key=openai_key,
        )

    endpoint = os.getenv("AZURE_OPENAI_ENDPOINT")
    api_key = os.getenv("AZURE_OPENAI_API_KEY")
    if not endpoint or not api_key:
        raise ValueError(
            "No chat model configured. Set OPENAI_API_KEY, or "
            "AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_API_KEY."
        )

    # Pin the API version explicitly. Semantic Kernel 1.44 defaults to a preview
    # version (2025-08-28) that older Azure OpenAI resources reject with a bare
    # 404 "Resource not found" — indistinguishable from a missing deployment.
    return AzureChatCompletion(
        service_id=SERVICE_ID,
        deployment_name=os.getenv("AZURE_OPENAI_CHAT_DEPLOYMENT_NAME", "gpt-4o"),
        endpoint=endpoint,
        api_key=api_key,
        api_version=os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21"),
    )


def _strip_code_fences(text: str) -> str:
    """Models occasionally wrap HTML in ```html fences despite instructions."""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return text

    lines = stripped.splitlines()
    lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines)
