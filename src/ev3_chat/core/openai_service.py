from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion, ChatCompletionMessage


class OpenAIService:
    def __init__(
        self,
        model: str,
        client: AsyncOpenAI | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        reasoning_effort: str | None = "none",
    ):
        self.client = client or AsyncOpenAI(base_url=base_url, api_key=api_key)
        self.model = model
        # "none" disables chain-of-thought on reasoning models (faster).
        # Set to None to omit the param (servers that reject unknown fields).
        self.reasoning_effort = reasoning_effort

    def add_user_message(self, messages: list, message):
        messages.append({"role": "user", "content": message})

    def add_assistant_message(
        self, messages: list, message: ChatCompletionMessage
    ):
        assistant_message: dict = {
            "role": "assistant",
            "content": message.content,
        }
        if message.tool_calls:
            assistant_message["tool_calls"] = [
                {
                    "id": tool_call.id,
                    "type": "function",
                    "function": {
                        "name": tool_call.function.name,
                        "arguments": tool_call.function.arguments,
                    },
                }
                for tool_call in message.tool_calls
            ]
        messages.append(assistant_message)

    def add_tool_result_messages(self, messages: list, tool_results: list):
        for result in tool_results:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": result["tool_call_id"],
                    "content": result["content"],
                }
            )

    def text_from_message(self, message: ChatCompletionMessage) -> str:
        return message.content or ""

    async def chat(
        self,
        messages,
        system=None,
        temperature=1.0,
        tools=None,
    ) -> ChatCompletion:
        api_messages = list(messages)
        if system:
            api_messages = [{"role": "system", "content": system}] + api_messages

        params = {
            "model": self.model,
            "messages": api_messages,
            "temperature": temperature,
        }

        if tools:
            params["tools"] = tools

        if self.reasoning_effort is not None:
            # OpenAI / LM Studio: none | minimal | low | medium | high | xhigh
            params["reasoning_effort"] = self.reasoning_effort

        return await self.client.chat.completions.create(**params)
