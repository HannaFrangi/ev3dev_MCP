from ev3_chat.core.openai_service import OpenAIService
from ev3_chat.core.tools import ToolManager
from ev3_chat.mcp_client import MCPClient

EV3_SYSTEM_PROMPT = """You control a LEGO Mindstorms EV3 robot through MCP tools.
Available tools: move_forward, move_backward, turn_left, turn_right, stop, beep, list_connected_devices, robot_status.
Prefer short durations and moderate speeds unless the user asks otherwise.
Call tools when the user wants motion or status; briefly confirm what happened after tool results.
If dry-run is on, treat results as simulated success and say so briefly when relevant."""


class Chat:
    def __init__(
        self, openai_service: OpenAIService, clients: dict[str, MCPClient]
    ):
        self.openai_service: OpenAIService = openai_service
        self.clients: dict[str, MCPClient] = clients
        self.messages: list[dict] = []

    async def _process_query(self, query: str):
        self.messages.append({"role": "user", "content": query})

    async def run(
        self,
        query: str,
    ) -> str:
        final_text_response = ""

        await self._process_query(query)

        while True:
            response = self.openai_service.chat(
                messages=self.messages,
                system=EV3_SYSTEM_PROMPT,
                tools=await ToolManager.get_all_tools(self.clients),
            )
            choice = response.choices[0]
            message = choice.message

            self.openai_service.add_assistant_message(self.messages, message)

            if choice.finish_reason == "tool_calls" or (
                message.tool_calls and choice.finish_reason != "stop"
            ):
                text = self.openai_service.text_from_message(message)
                if text:
                    print(text)
                tool_result_parts = await ToolManager.execute_tool_requests(
                    self.clients, message
                )

                self.openai_service.add_tool_result_messages(
                    self.messages, tool_result_parts
                )
            else:
                final_text_response = self.openai_service.text_from_message(
                    message
                )
                break

        return final_text_response
