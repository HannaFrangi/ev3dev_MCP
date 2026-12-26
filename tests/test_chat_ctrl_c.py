"""Ctrl+C in ev3-chat stops the robot. Runs the real chat in a real terminal."""

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ev3_chat.core.cli import CliApp

if sys.platform == "win32":
    pytest.skip("needs a Unix terminal", allow_module_level=True)

import pty

CTRL_C = "\x03"
MOVE = ("move_forward", {"duration_s": 4})


def wait_until(condition, timeout=10):
    deadline = time.time() + timeout
    while not condition():
        assert time.time() < deadline, "timed out"
        time.sleep(0.01)


class Model:
    """An OpenAI-compatible server that gives scripted replies.

    A reply is text, or a list of (tool, arguments) calls. `delay` holds back the next one.
    """

    def __init__(self) -> None:
        self.replies: list = []
        self.requests: list[dict] = []
        self.delay = 0.0
        model = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                model.requests.append(json.loads(body))
                delay, model.delay = model.delay, 0.0
                reply = json.dumps(model.completion(model.replies.pop(0))).encode()
                time.sleep(delay)
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(reply)))
                    self.end_headers()
                    self.wfile.write(reply)
                except OSError:
                    pass  # the chat gave up on this request

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/v1"

    @staticmethod
    def completion(reply) -> dict:
        message: dict = {"role": "assistant", "content": None}
        if isinstance(reply, str):
            message["content"] = reply
        else:
            message["tool_calls"] = [
                {
                    "id": f"call_{i}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }
                for i, (name, arguments) in enumerate(reply)
            ]
        reason = "stop" if isinstance(reply, str) else "tool_calls"
        return {
            "id": "completion",
            "object": "chat.completion",
            "created": 0,
            "model": "scripted",
            "choices": [{"index": 0, "message": message, "finish_reason": reason}],
        }


class Chat:
    """ev3-chat in a terminal we can type into and read."""

    def __init__(self, brick, model) -> None:
        self.keyboard, terminal = pty.openpty()
        script = Path(__file__).with_name("chat_in_terminal.py")
        self.process = subprocess.Popen(
            [sys.executable, str(script), str(brick.port)],
            stdin=terminal,
            stdout=terminal,
            stderr=terminal,
            start_new_session=True,
            env={
                **os.environ,
                "OPENAI_BASE_URL": model.url,
                "OPENAI_API_KEY": "unused",
                "OPENAI_MODEL": "scripted",
                "PROMPT_TOOLKIT_NO_CPR": "1",
                "TERM": "xterm",
            },
        )
        os.close(terminal)
        self.raw = ""
        threading.Thread(target=self._read, daemon=True).start()
        self.wait_for_prompt()

    def _read(self) -> None:
        while True:
            try:
                data = os.read(self.keyboard, 65536)
            except OSError:
                return
            if not data:
                return
            self.raw += data.decode(errors="replace")

    @property
    def screen(self) -> str:
        return re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", self.raw)

    def wait_for(self, text: str, timeout: float = 10) -> None:
        try:
            wait_until(lambda: text in self.screen, timeout)
        except AssertionError:
            pytest.fail(f"never saw {text!r}. Screen:\n{self.screen[-2000:]}")

    def wait_for_prompt(self, timeout: float = 10) -> None:
        self.wait_for("> ", timeout)
        time.sleep(0.2)  # let the prompt finish taking over the keyboard

    def type(self, text: str) -> None:
        self.raw = ""
        os.write(self.keyboard, text.encode())

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        os.close(self.keyboard)


@pytest.fixture
def model():
    model = Model()
    yield model
    model.server.shutdown()
    model.server.server_close()


@pytest.fixture
def chat(brick, model):
    chat = Chat(brick, model)
    yield chat
    print(f"Chat screen since the last key press:\n{chat.screen}")  # shown on failure
    chat.close()


def test_ctrl_c_stops_a_moving_robot(brick, model, chat):
    model.replies = [[MOVE]]
    chat.type("go\r")
    wait_until(lambda: brick.moving() == {"outB", "outC"})

    chat.type(CTRL_C)

    wait_until(lambda: brick.moving() == set(), timeout=2)
    chat.wait_for("Robot stopped")


def test_ctrl_c_cancels_moves_the_model_had_queued(brick, model, chat):
    model.replies = [[MOVE, ("move_backward", {"duration_s": 1})], "unexpected"]
    chat.type("go\r")
    wait_until(lambda: "run outC" in brick.events())

    chat.type(CTRL_C)
    chat.wait_for("Robot stopped")
    time.sleep(1)

    assert brick.events().count("run outB") == 1
    assert len(model.requests) == 1


def test_ctrl_c_while_the_model_is_thinking_discards_its_answer(brick, model, chat):
    model.replies, model.delay = [[MOVE]], 2
    chat.type("go\r")
    wait_until(lambda: model.requests)

    chat.type(CTRL_C)
    chat.wait_for("Robot stopped", timeout=1.5)
    time.sleep(2)  # the model's answer has arrived by now

    assert "run outB" not in brick.events()


def test_chat_carries_on_after_ctrl_c(brick, model, chat):
    model.replies = [[MOVE], "All good."]
    chat.type("go\r")
    wait_until(lambda: "run outC" in brick.events())
    chat.type(CTRL_C)
    chat.wait_for("Robot stopped")
    chat.wait_for_prompt()

    chat.type("are you ok?\r")
    chat.wait_for("All good.")

    # The API rejects a history that has a tool call without an answer.
    history = model.requests[-1]["messages"]
    asked = [c["id"] for m in history for c in m.get("tool_calls", [])]
    answered = [m["tool_call_id"] for m in history if m["role"] == "tool"]
    assert asked == answered == ["call_0"]


def test_ctrl_c_warns_if_the_robot_could_not_be_reached(brick, model, chat):
    model.replies = [[MOVE]]
    chat.type("go\r")
    wait_until(lambda: "run outC" in brick.events())
    brick.shut_down()

    chat.type(CTRL_C)

    chat.wait_for("could not confirm")
    assert "Robot stopped" not in chat.screen


def test_ctrl_c_stops_the_robot_even_if_the_request_breaks():
    class BreaksWhenCancelled:
        stopped = False

        async def run(self, query):
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                raise RuntimeError("connection broke") from None

        async def stop_robot(self):
            self.stopped = True

    async def press_ctrl_c_during_a_request():
        press = (os.kill, os.getpid(), signal.SIGINT)
        asyncio.get_running_loop().call_later(0.1, *press)
        return await CliApp(agent)._answer("go")

    agent = BreaksWhenCancelled()

    assert asyncio.run(press_ctrl_c_during_a_request()) is None
    assert agent.stopped


def test_second_ctrl_c_quits_if_the_robot_does_not_answer(brick, model, chat):
    model.replies = [[MOVE]]
    chat.type("go\r")
    wait_until(lambda: "run outC" in brick.events())
    brick.go_silent_on_next_command = True
    chat.type(CTRL_C)
    chat.wait_for("Stopping the robot")
    wait_until(lambda: "off outB" in brick.events())

    chat.type(CTRL_C)

    chat.process.wait(timeout=10)
    assert "Traceback" not in chat.screen


def test_ctrl_c_at_the_prompt_still_quits(chat):
    chat.type(CTRL_C)

    assert chat.process.wait(timeout=10) == 0
