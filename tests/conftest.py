"""A pretend EV3: a real SSH server on localhost that runs the commands it is sent."""

from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import anyio
import paramiko
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from chat_harness import Chat, Model
from ev3_mcp import server, ssh_runner
from ev3_mcp.config import Settings

FAKE_LIBRARY = Path(__file__).parent / "fake_brick"
LARGE, MEDIUM, NXT = "lego-ev3-l-motor", "lego-ev3-m-motor", "lego-nxt-motor"


def run_with_client(scenario):
    """Run `scenario(call)`, where `await call(tool, **arguments)` goes through MCP."""

    async def main():
        async with create_connected_server_and_client_session(
            server.mcp._mcp_server
        ) as client:

            async def call(tool, **arguments):
                result = await client.call_tool(tool, arguments)
                assert not result.isError, result.content
                return json.loads(result.content[0].text)

            await scenario(call)

    anyio.run(main)


class _Session(paramiko.ServerInterface):
    def __init__(self, brick: Brick) -> None:
        self.brick = brick

    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL

    def get_allowed_auths(self, username):
        return "password"

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_exec_request(self, channel, command):
        threading.Thread(
            target=self.brick.execute, args=(channel, command.decode()), daemon=True
        ).start()
        return True


class Brick:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.go_silent_on_next_command = False
        self.drop_link_after_next_command = False
        self._transports: list[paramiko.Transport] = []
        self._silent_channels: list[paramiko.Channel] = []
        self._host_key = paramiko.RSAKey.generate(2048)
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.port = self._socket.getsockname()[1]
        self.plug_in("B", LARGE)
        self.plug_in("C", LARGE)
        threading.Thread(target=self._accept, daemon=True).start()

    # --- what a person at the robot can do or see ---

    def plug_in(self, port: str, driver: str) -> None:
        (self.root / f"out{port}.until").write_text("0")
        (self.root / f"out{port}.position").write_text("250")
        (self.root / f"out{port}.driver").write_text(driver)

    def wire(self, **drivers: str) -> None:
        """Unplug everything, then plug in e.g. A=LARGE, D=MEDIUM."""
        for path in self.root.glob("out*"):
            path.unlink()
        for port, driver in drivers.items():
            self.plug_in(port, driver)

    def speeds(self) -> dict[str, int]:
        """Signed speed of every motor that has run, by port letter."""
        return {
            path.stem[-1]: int(path.read_text()) for path in self.root.glob("out*.speed")
        }

    def events(self) -> list[str]:
        path = self.root / "events"
        lines = path.read_text().splitlines() if path.exists() else []
        return [line.split(" ", 1)[1] for line in lines]

    def moving(self) -> set[str]:
        return {
            path.stem
            for path in self.root.glob("out*.until")
            if time.time() < float(path.read_text())
        }

    def slow_next_import(self, seconds: float) -> None:
        (self.root / "slow_next_import").write_text(str(seconds))

    def drop_connections(self) -> None:
        for transport in self._transports:
            transport.close()

    def shut_down(self) -> None:
        # On Linux, close alone leaves a waiting accept() to take one more connection.
        with contextlib.suppress(OSError):
            self._socket.shutdown(socket.SHUT_RDWR)
        self._socket.close()
        self.drop_connections()

    # --- SSH server ---

    def _accept(self) -> None:
        while True:
            try:
                connection, _ = self._socket.accept()
            except OSError:
                return
            transport = paramiko.Transport(connection)
            transport.add_server_key(self._host_key)
            self._transports.append(transport)
            transport.start_server(server=_Session(self))

    def execute(self, channel: paramiko.Channel, command: str) -> None:
        if self.drop_link_after_next_command:
            self.drop_link_after_next_command = False
            while channel.recv(65536):
                pass
            self.drop_connections()
            return
        silent, self.go_silent_on_next_command = self.go_silent_on_next_command, False

        process = subprocess.Popen(
            ["/bin/sh", "-c", command],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={
                "PATH": os.environ["PATH"],
                "PYTHONPATH": str(FAKE_LIBRARY),
                "PYTHONDONTWRITEBYTECODE": "1",
                "FAKE_BRICK_DIR": str(self.root),
            },
        )
        threading.Thread(
            target=self._feed, args=(channel, process), daemon=True
        ).start()
        out, err = process.stdout.read(), process.stderr.read()
        status = process.wait()
        if silent:
            self._silent_channels.append(channel)  # link looks open, nothing arrives
            return
        try:
            channel.sendall(out)
            channel.sendall_stderr(err)
            if status >= 0:  # sshd reports no exit status for a killed process
                channel.send_exit_status(status)
            channel.close()
        except (OSError, EOFError, paramiko.SSHException):
            pass  # the client has gone

    @staticmethod
    def _feed(channel: paramiko.Channel, process: subprocess.Popen) -> None:
        try:
            while data := channel.recv(65536):
                process.stdin.write(data)
            process.stdin.close()
        except OSError:
            pass  # the process was killed


@pytest.fixture
def brick(tmp_path):
    brick = Brick(tmp_path)
    yield brick
    brick.shut_down()


@pytest.fixture
def runner(brick, monkeypatch):
    """The real SSHRunner, connected to the pretend brick and used by the MCP tools."""
    # stop kills processes by tag, so test runs must not share one
    monkeypatch.setattr(ssh_runner, "DRIVE_PROCESS_TAG", f"ev3_test_{uuid.uuid4().hex}")
    connect = paramiko.SSHClient.connect
    monkeypatch.setattr(
        paramiko.SSHClient,
        "connect",
        lambda self, **kwargs: connect(self, port=brick.port, **kwargs),
    )
    runner = ssh_runner.SSHRunner(
        Settings(
            host="127.0.0.1",
            user="robot",
            password="maker",
            ssh_key_path=Path("unused"),
            dry_run=False,
            python_bin=sys.executable,
            left_motor="B",
            right_motor="C",
            default_speed=40,
            max_speed=80,
            default_duration=1.0,
            max_duration=5.0,
        )
    )
    monkeypatch.setattr(ssh_runner, "_runner", runner)
    yield runner
    runner.close()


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
