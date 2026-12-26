"""The real ev3-chat in a real terminal, talking to a scripted model."""

import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


def wait_until(condition, timeout=10):
    deadline = time.time() + timeout
    while not condition():
        assert time.time() < deadline, "timed out"
        time.sleep(0.01)


class Model:
    """An OpenAI-compatible server that gives scripted replies.

    A reply is text, a list of (tool, arguments) calls, or an HTTP error status.
    `delay` holds back the next one.
    """

    def __init__(self) -> None:
        self.replies: list = []
        self.requests: list[dict] = []
        self.delay = 0.0
        self.finish_reason_for_tools = "tool_calls"
        model = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                model.requests.append(json.loads(body))
                delay, model.delay = model.delay, 0.0
                reply = model.replies.pop(0)
                status = reply if isinstance(reply, int) else 200
                content = (
                    {"error": {"message": "scripted failure"}}
                    if status != 200
                    else model.completion(reply)
                )
                reply = json.dumps(content).encode()
                time.sleep(delay)
                try:
                    self.send_response(status)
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

    def completion(self, reply) -> dict:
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
        reason = "stop" if isinstance(reply, str) else self.finish_reason_for_tools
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
        import pty  # Unix only

        self.keyboard, terminal = pty.openpty()
        script = Path(__file__).with_name("chat_in_terminal.py")
        self.process = subprocess.Popen(
            [sys.executable, str(script), str(brick.port), str(brick.sysfs)],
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
