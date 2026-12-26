"""`stop` has to win over whatever the robot is doing."""

import json
import threading
import time

import anyio
import paramiko
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from conftest import LARGE, MEDIUM
from ev3_mcp import server, ssh_runner

pytestmark = pytest.mark.usefixtures("runner")


def run_with_client(scenario):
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


async def until_event(brick, event):
    with anyio.fail_after(10):
        while event not in brick.events():
            await anyio.sleep(0.01)


def interrupt(brick, tool, arguments, wait_for, with_tool="stop", with_arguments=None):
    """Start `tool`, call stop once `wait_for` happens, and report what followed."""
    seen = {}

    async def scenario(call):
        async def start():
            seen["interrupted"] = await call(tool, **arguments)

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(start)
            await until_event(brick, wait_for)
            seen["moving_before"] = brick.moving()
            seen["stop"] = await call(with_tool, **(with_arguments or {}))
            seen["moving_after"] = brick.moving()

    run_with_client(scenario)
    return seen


def test_stop_halts_a_move_in_progress(brick):
    seen = interrupt(brick, "move_forward", {"duration_s": 4}, wait_for="run outC")

    assert seen["moving_before"] == {"outB", "outC"}
    assert seen["stop"]["ok"] is True
    assert seen["moving_after"] == set()
    assert seen["interrupted"]["ok"] is False
    assert seen["interrupted"]["stopped"] is True


@pytest.mark.parametrize(
    "tool, port, driver",
    [("move_large_motor", "A", LARGE), ("turn_left", "C", MEDIUM)],
)
def test_stop_halts_motors_outside_the_large_drive_pair(brick, tool, port, driver):
    brick.plug_in(port, driver)

    seen = interrupt(
        brick,
        tool,
        {"motor_port": port, "duration_s": 4},
        wait_for=f"run out{port}",
    )

    assert seen["moving_before"] == {f"out{port}"}
    assert seen["stop"]["ok"] is True
    assert seen["moving_after"] == set()


def test_stop_cancels_the_rest_of_a_sequence(brick):
    seen = interrupt(
        brick,
        "run_sequence",
        {
            "steps": [
                {"action": "move_forward", "duration_s": 2},
                {"action": "beep"},
                {"action": "move_backward", "duration_s": 0.1},
            ],
            "stop_on_error": False,
        },
        wait_for="run outC",
    )

    assert seen["interrupted"]["ok"] is False
    assert seen["interrupted"]["stopped_at"] == 0
    assert "beep" not in brick.events()
    assert brick.events().count("run outB") == 1


def test_stop_cancels_a_move_the_brick_is_still_loading(brick, runner):
    brick.slow_next_import(1.0)
    move = threading.Thread(
        target=runner.run_action,
        args=(
            "move_forward",
            {"left_port": "B", "right_port": "C", "speed_pct": 40, "duration_s": 2},
        ),
    )
    move.start()
    while (brick.root / "slow_next_import").exists():
        time.sleep(0.01)

    run_with_client(lambda call: call("stop"))
    move.join()
    time.sleep(1.2)  # long enough for the move to have finished loading

    assert "run outB" not in brick.events()


def test_stop_cancels_a_move_that_has_not_been_launched_yet(
    brick, runner, monkeypatch
):
    """The whole stop fits in before the move's process exists, so there is none to kill."""
    exec_command = paramiko.SSHClient.exec_command
    commands = []

    def stop_just_before_first_command(self, *args, **kwargs):
        commands.append(args)
        if len(commands) == 1:
            assert runner.run_action("stop", bypass_lock=True)["ok"] is True
        return exec_command(self, *args, **kwargs)

    monkeypatch.setattr(
        paramiko.SSHClient, "exec_command", stop_just_before_first_command
    )

    result = server.move_forward(duration_s=0.1, speed_pct=40)

    assert result["stopped"] is True
    assert "run outB" not in brick.events()


def test_a_sequence_that_starts_with_stop_interrupts_a_move(brick):
    seen = interrupt(
        brick,
        "move_forward",
        {"duration_s": 4},
        wait_for="run outC",
        with_tool="run_sequence",
        with_arguments={"steps": [{"action": "stop"}, {"action": "beep"}]},
    )

    assert seen["stop"]["ok"] is True
    assert seen["moving_after"] == set()
    assert seen["interrupted"]["stopped"] is True


def test_a_stop_step_does_not_cancel_its_own_sequence(brick):
    async def scenario(call):
        result = await call(
            "run_sequence",
            steps=[
                {"action": "move_forward", "duration_s": 0.1},
                {"action": "stop"},
                {"action": "beep"},
            ],
        )
        assert result["ok"] is True

    run_with_client(scenario)

    assert brick.events()[-1] == "beep"


def test_another_move_is_rejected_between_sequence_steps(brick):
    seen = interrupt(
        brick,
        "run_sequence",
        {
            "steps": [
                {"action": "beep"},
                {"action": "move_forward", "duration_s": 0.1},
            ]
        },
        wait_for="beep",
        with_tool="move_backward",
        with_arguments={"duration_s": 0.1},
    )

    assert seen["stop"]["busy"] is True
    assert seen["interrupted"]["ok"] is True
    assert brick.events().count("run outB") == 1


def test_simultaneous_first_calls_share_one_runner(monkeypatch):
    """Two runners would mean two drive locks, and stop would clear the wrong one."""
    load_settings = ssh_runner.load_settings

    def slow_load_settings():
        time.sleep(0.05)
        return load_settings()

    monkeypatch.setattr(ssh_runner, "load_settings", slow_load_settings)
    monkeypatch.setattr(ssh_runner, "_runner", None)
    runners = []
    threads = [
        threading.Thread(target=lambda: runners.append(ssh_runner.get_runner()))
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert runners[0] is runners[1]
