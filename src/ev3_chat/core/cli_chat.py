import json

from mcp.types import Prompt

from ev3_chat.core.chat import Chat
from ev3_chat.core.openai_service import OpenAIService
from ev3_chat.mcp_client import MCPClient


class CliChat(Chat):
    def __init__(
        self,
        ev3_client: MCPClient,
        clients: dict[str, MCPClient],
        openai_service: OpenAIService,
    ):
        super().__init__(clients=clients, openai_service=openai_service)
        self.ev3_client: MCPClient = ev3_client

    async def list_prompts(self) -> list[Prompt]:
        try:
            return await self.ev3_client.list_prompts()
        except Exception:
            return []

    async def list_tool_names(self) -> list[str]:
        tools = await self.ev3_client.list_tools()
        return [t.name for t in tools]

    async def stop_robot(self) -> None:
        """Stop the robot now, without asking the model. Raises if that failed."""
        result = await self.ev3_client.call_tool("stop", {})
        text = result.content[0].text
        if result.isError:
            raise RuntimeError(text)
        outcome = json.loads(text)
        if not outcome["ok"]:
            raise RuntimeError(outcome["error"])

    async def _process_query(self, query: str):
        prompt = f"""The user wants to control the EV3 robot:
<query>
{query}
</query>

Use the EV3 MCP tools to carry out their request.
For multi-step plans, prefer run_sequence with all steps in order.
Answer briefly after tools run. Do not invent tool results.
"""
        self.messages.append({"role": "user", "content": prompt})
