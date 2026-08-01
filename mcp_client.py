"""Smoke-test helper: connect to the EV3 MCP server and list tools (no LLM)."""

from ev3_chat.mcp_client import main

if __name__ == "__main__":
    import asyncio
    import sys

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    asyncio.run(main())
