"""The chat's connection to its MCP servers."""

import asyncio
import sys

from ev3_chat.mcp_client import MCPClient

# Once the client hangs up, sends one more message and then takes a moment to finish.
SERVER = """
import json, sys, time

def send(message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)

for line in sys.stdin:
    request = json.loads(line)
    if request["method"] == "initialize":
        send({"id": request["id"], "result": {
            "protocolVersion": request["params"]["protocolVersion"],
            "capabilities": {},
            "serverInfo": {"name": "test", "version": "1"},
        }})

send({"method": "notifications/message", "params": {"level": "info", "data": "bye"}})
time.sleep(0.3)
open(sys.argv[1], "w").close()
"""


def test_a_server_can_finish_its_work_while_the_chat_quits(tmp_path):
    """It may still be stopping the robot."""
    script, finished = tmp_path / "server.py", tmp_path / "finished"
    script.write_text(SERVER)

    async def connect_and_quit():
        async with MCPClient(sys.executable, [str(script), str(finished)]):
            pass

    asyncio.run(connect_and_quit())

    assert finished.exists()
