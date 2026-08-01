import json
from typing import List, Optional

from mcp.types import CallToolResult, TextContent
from openai.types.chat import ChatCompletionMessage

from ev3_chat.mcp_client import MCPClient


class ToolManager:
    @classmethod
    async def get_all_tools(cls, clients: dict[str, MCPClient]) -> list[dict]:
        """Gets all tools from the provided clients in OpenAI format."""
        tools = []
        for client in clients.values():
            tool_models = await client.list_tools()
            tools += [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.inputSchema,
                    },
                }
                for t in tool_models
            ]
        return tools

    @classmethod
    async def _find_client_with_tool(
        cls, clients: list[MCPClient], tool_name: str
    ) -> Optional[MCPClient]:
        """Finds the first client that has the specified tool."""
        for client in clients:
            tools = await client.list_tools()
            tool = next((t for t in tools if t.name == tool_name), None)
            if tool:
                return client
        return None

    @classmethod
    async def execute_tool_requests(
        cls, clients: dict[str, MCPClient], message: ChatCompletionMessage
    ) -> List[dict]:
        """Executes OpenAI tool calls against the provided clients."""
        if not message.tool_calls:
            return []

        tool_result_messages: list[dict] = []
        for tool_call in message.tool_calls:
            tool_call_id = tool_call.id
            tool_name = tool_call.function.name
            try:
                tool_input = json.loads(tool_call.function.arguments or "{}")
            except json.JSONDecodeError:
                tool_result_messages.append(
                    {
                        "tool_call_id": tool_call_id,
                        "content": json.dumps(
                            {"error": "Invalid tool arguments JSON"}
                        ),
                    }
                )
                continue

            client = await cls._find_client_with_tool(
                list(clients.values()), tool_name
            )

            if not client:
                tool_result_messages.append(
                    {
                        "tool_call_id": tool_call_id,
                        "content": json.dumps(
                            {"error": "Could not find that tool"}
                        ),
                    }
                )
                continue

            try:
                tool_output: CallToolResult | None = await client.call_tool(
                    tool_name, tool_input
                )
                items = []
                if tool_output:
                    items = tool_output.content
                content_list = [
                    item.text for item in items if isinstance(item, TextContent)
                ]
                content_json = json.dumps(content_list)
                if tool_output and tool_output.isError:
                    content_json = json.dumps({"error": content_list})
                tool_result_messages.append(
                    {
                        "tool_call_id": tool_call_id,
                        "content": content_json,
                    }
                )
            except Exception as e:
                error_message = f"Error executing tool '{tool_name}': {e}"
                print(error_message)
                tool_result_messages.append(
                    {
                        "tool_call_id": tool_call_id,
                        "content": json.dumps({"error": error_message}),
                    }
                )

        return tool_result_messages
