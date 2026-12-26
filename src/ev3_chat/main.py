import asyncio
import os
import sys
from contextlib import AsyncExitStack

from dotenv import load_dotenv
from openai import AsyncOpenAI

from ev3_chat.core.cli import CliApp
from ev3_chat.core.cli_chat import CliChat
from ev3_chat.core.openai_service import OpenAIService
from ev3_chat.mcp_client import MCPClient

load_dotenv()

# Default: Hugging Face Inference Providers (OpenAI-compatible).
# Override OPENAI_BASE_URL for LM Studio / other local servers.
HF_ROUTER_URL = "https://router.huggingface.co/v1"
DEFAULT_HF_MODEL = "meta-llama/Llama-3.3-70B-Instruct"

openai_base_url = os.getenv("OPENAI_BASE_URL", HF_ROUTER_URL)
openai_api_key = (
    os.getenv("OPENAI_API_KEY")
    or os.getenv("HF_TOKEN")
    or ""
)
openai_model = os.getenv("OPENAI_MODEL", "")

if not openai_api_key:
    raise SystemExit(
        "Missing API key: set HF_TOKEN or OPENAI_API_KEY in .env "
        "(create a token at https://huggingface.co/settings/tokens with "
        "Inference Providers permission)."
    )

openai_client = AsyncOpenAI(base_url=openai_base_url, api_key=openai_api_key)


async def _resolve_model() -> str:
    model = openai_model.strip() if openai_model else ""
    if model:
        return model
    # HF router needs an explicit model id; local servers can auto-pick.
    if "huggingface.co" in openai_base_url:
        return DEFAULT_HF_MODEL
    models = await openai_client.models.list()
    assert models.data, (
        "Error: No models available at OPENAI_BASE_URL. "
        "Set OPENAI_MODEL in .env or load a model in LM Studio."
    )
    return models.data[0].id


def _ev3_server_command() -> tuple[str, list[str]]:
    if os.getenv("USE_UV", "1") == "1":
        return "uv", ["run", "python", "-m", "ev3_mcp.server"]
    return sys.executable, ["-m", "ev3_mcp.server"]


async def async_main() -> None:
    model = await _resolve_model()
    # Default "none" skips thinking tokens on reasoning models (faster tool calls).
    # Set OPENAI_REASONING_EFFORT=low|medium|high to enable, or empty to omit.
    raw_effort = os.getenv("OPENAI_REASONING_EFFORT", "none").strip().lower()
    reasoning_effort = raw_effort if raw_effort else None
    openai_service = OpenAIService(
        model=model,
        client=openai_client,
        reasoning_effort=reasoning_effort,
    )

    server_scripts = sys.argv[1:]
    clients: dict[str, MCPClient] = {}
    command, args = _ev3_server_command()

    async with AsyncExitStack() as stack:
        ev3_client = await stack.enter_async_context(
            MCPClient(command=command, args=args)
        )
        clients["ev3_client"] = ev3_client

        for i, server_script in enumerate(server_scripts):
            client_id = f"client_{i}_{server_script}"
            client = await stack.enter_async_context(
                MCPClient(command="uv", args=["run", server_script])
            )
            clients[client_id] = client

        chat = CliChat(
            ev3_client=ev3_client,
            clients=clients,
            openai_service=openai_service,
        )

        cli = CliApp(chat)
        await cli.initialize()
        await cli.run()


def main() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        pass  # Ctrl+C is how you quit


if __name__ == "__main__":
    main()
