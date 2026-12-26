import asyncio
import json

from ev3_chat.core.openai_service import OpenAIService
from ev3_chat.core.tools import ToolManager
from ev3_chat.mcp_client import MCPClient

EV3_SYSTEM_PROMPT = """You control a LEGO Mindstorms EV3 robot through MCP tools.
Available tools: run_sequence, move_forward, move_backward, turn_left, turn_right, move_motor, calibrate_motor_position, stop, beep, list_connected_devices, robot_status.

For multi-step or complex requests (several moves/turns/beeps), call run_sequence ONCE with an ordered steps list instead of many separate tool calls.
Example steps: [{"action":"move_forward","duration_s":10,"speed_pct":30},{"action":"turn_left"},{"action":"move_forward","duration_s":3},{"action":"stop"},{"action":"beep"}]
Use single tools only for one simple action.
When the user names a port (e.g. "turn motor A"), use move_motor. The robot detects what is plugged in, so never ask for the motor type.
If a tool says a port is empty or the wiring is unclear, tell the user what is connected instead of guessing another port.
Prefer the user's requested durations and speeds; otherwise use moderate defaults.
Briefly confirm what ran after tool results.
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

    def _end_early(self, reason: str) -> None:
        """Leave a history the API accepts and the model understands.

        The API rejects a history that has a tool call without an answer.
        """
        for tool_call in self.messages[-1].get("tool_calls", []):
            self.messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "content": json.dumps(
                        {"error": f"{reason} This action may have partly run."}
                    ),
                }
            )
        self.messages.append({"role": "assistant", "content": reason})

    async def run(self, query: str) -> str:
        """Answer a query, running tools as needed. Can be cancelled at any point."""
        try:
            return await self._run(query)
        except asyncio.CancelledError:
            self._end_early("The user interrupted this request to stop the robot.")
            raise
        except Exception:
            self._end_early("This request failed before it was finished.")
            raise

    async def _run(self, query: str) -> str:
        final_text_response = ""

        await self._process_query(query)

        while True:
            response = await self.openai_service.chat(
                messages=self.messages,
                system=EV3_SYSTEM_PROMPT,
                tools=await ToolManager.get_all_tools(self.clients),
            )
            choice = response.choices[0]
            message = choice.message

            self.openai_service.add_assistant_message(self.messages, message)

            # Not finish_reason: some providers report "stop" alongside tool calls.
            if message.tool_calls:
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
