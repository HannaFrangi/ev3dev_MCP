"""A pretend EV3: a real SSH server on localhost that runs the commands it is sent."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path

import anyio
import paramiko
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from chat_harness import Chat, Model
from fake_motor import FakeMotor
from ev3_mcp import brick_shell, server, ssh_runner
from ev3_mcp.config import Settings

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
        self.shell = "/bin/sh"
        self.sysfs = root / "sys"
        self._events = root / "events"
        self._programs = root / "bin"
        self._programs.mkdir()
        beep = self._programs / "beep"
        beep.write_text(f"#!/bin/sh\necho beep >>{self._events}\nsleep 0.5\n")
        beep.chmod(0o755)

        self.go_silent_on_next_command = False
        self.drop_link_on_next_command = False
        self.drop_link_after_next_command = False
        self.delay_next_input = 0.0
        self.input_is_delayed = threading.Event()

        self._motors: dict[str, FakeMotor] = {}
        self._plugged_in = 0
        self._transports: list[paramiko.Transport] = []
        self._silent_channels: list[paramiko.Channel] = []
        self._host_key = paramiko.RSAKey.generate(2048)
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.port = self._socket.getsockname()[1]
        self.wire(B=LARGE, C=LARGE)
        threading.Thread(target=self._accept, daemon=True).start()

    # --- what a person at the robot can do or see ---

    def plug_in(self, port: str, driver: str) -> None:
        if port in self._motors:
            self._unplug(port)
        # ev3dev numbers motors in the order they are plugged in, not by port
        directory = self.sysfs / "tacho-motor" / f"motor{self._plugged_in}"
        self._plugged_in += 1
        self._motors[port] = FakeMotor(directory, port, driver, self._log)

    def _unplug(self, port: str) -> None:
        motor = self._motors.pop(port)
        motor.unplug()
        shutil.rmtree(motor._directory)

    def wire(self, **drivers: str) -> None:
        """Unplug every motor, then plug in e.g. D=MEDIUM, A=LARGE."""
        for port in list(self._motors):
            self._unplug(port)
        for port in sorted(drivers, reverse=True):
            self.plug_in(port, drivers[port])

    def plug_in_sensor(self, number: int, driver: str, mode: str) -> None:
        directory = self.sysfs / "lego-sensor" / f"sensor{number}"
        directory.mkdir(parents=True)
        (directory / "address").write_text(f"ev3-ports:in{number}\n")
        (directory / "driver_name").write_text(driver + "\n")
        (directory / "mode").write_text(mode + "\n")

    def _log(self, event: str) -> None:
        with self._events.open("a") as f:
            f.write(event + "\n")

    def events(self) -> list[str]:
        return self._events.read_text().splitlines() if self._events.exists() else []

    def moving(self) -> set[str]:
        return {f"out{port}" for port, motor in self._motors.items() if motor.moving()}

    def speeds(self) -> dict[str, int]:
        """Signed speed, in percent, of every motor that has run, by port letter."""
        return {
            port: motor.last_speed
            for port, motor in self._motors.items()
            if motor.last_speed is not None
        }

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
        if self.drop_link_on_next_command:
            self.drop_link_on_next_command = False
            self.drop_connections()
            return
        if self.drop_link_after_next_command:
            self.drop_link_after_next_command = False
            while channel.recv(65536):
                pass
            self.drop_connections()
            return
        silent, self.go_silent_on_next_command = self.go_silent_on_next_command, False
        delay, self.delay_next_input = self.delay_next_input, 0.0

        process = subprocess.Popen(
            [self.shell, "-c", command],
            bufsize=0,  # nothing left to flush if the process is killed
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={"PATH": f"{self._programs}:/usr/bin:/bin"},
        )
        got_input = threading.Event()
        threading.Thread(
            target=self._feed, args=(channel, process, delay, got_input), daemon=True
        ).start()
        try:
            while data := os.read(process.stdout.fileno(), 65536):
                if not (silent and got_input.is_set()):
                    channel.sendall(data)
            err = process.stderr.read()
            status = process.wait()
            if silent:
                self._silent_channels.append(channel)  # link looks open, nothing comes
                return
            channel.sendall_stderr(err)
            if status >= 0:  # sshd reports no exit status for a killed process
                channel.send_exit_status(status)
            channel.close()
        except (OSError, EOFError, paramiko.SSHException):
            pass  # the client has gone

    def _feed(self, channel, process, delay: float, got_input: threading.Event) -> None:
        try:
            while data := channel.recv(65536):
                got_input.set()
                if delay:
                    self.input_is_delayed.set()
                    time.sleep(delay)
                process.stdin.write(data)
                process.stdin.flush()
            got_input.set()
            process.stdin.close()
        except OSError:
            pass  # the process was killed


@pytest.fixture
def brick(tmp_path):
    brick = Brick(tmp_path)
    yield brick
    brick.shut_down()
    brick.wire()


@pytest.fixture
def runner(brick, monkeypatch):
    """The real SSHRunner, connected to the pretend brick and used by the MCP tools."""
    # stop kills processes by tag, so test runs must not share one
    tag = f"ev3_test_{uuid.uuid4().hex}"
    monkeypatch.setattr(brick_shell, "DRIVE_PROCESS_TAG", tag)
    monkeypatch.setattr(brick_shell, "SYSFS", str(brick.sysfs))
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
