"""The shell commands themselves, which the EV3 runs with bash and other shells may too."""

import shutil
import subprocess

import pytest

from conftest import LARGE, MEDIUM
from ev3_mcp import brick_shell, server


@pytest.mark.parametrize("shell", ["bash", "dash"])
def test_every_action_works_in(shell, brick, runner):
    brick.shell = shutil.which(shell) or pytest.skip(f"{shell} is not installed")
    brick.wire(A=MEDIUM, B=LARGE, C=LARGE)

    for result in (
        server.move_forward(duration_s=0.05, speed_pct=40),
        server.turn_left(motor_port=None, duration_s=0.05, speed_pct=40),
        server.move_motor(motor_port="C", duration_s=0.05, speed_pct=40),
        server.calibrate_motor_position(motor_port="A"),
        server.list_connected_devices(),
        server.stop(),
        server.beep(),
    ):
        assert result["ok"] is True, result


def test_a_move_returns_once_the_motors_have_finished(brick, runner):
    result = server.move_forward(duration_s=0.4, speed_pct=40)

    assert result["ok"] is True
    assert brick.speeds() == {"B": -40, "C": 40}
    assert brick.moving() == set()


@pytest.mark.parametrize("ending, runs", [("\n", True), ("", False)])
def test_a_line_that_was_cut_off_is_not_run(brick, runner, ending, runs):
    """If the link drops partway through a line, the shell sees it without its ending."""
    motor = next((brick.sysfs / "tacho-motor").glob("motor*")).name

    subprocess.run(
        ["/bin/sh", "-c", brick_shell.shell_command("move_forward")],
        input=f"echo run-timed >{motor}/command; wait_for {motor}{ending}",
        text=True,
        stdout=subprocess.DEVNULL,
        timeout=5,
    )

    assert bool(brick.events()) is runs


def test_a_motor_unplugged_after_detection_is_an_error(brick, runner, monkeypatch):
    plan = brick_shell.plan

    def unplug_after_planning(*args):
        planned = plan(*args)
        brick.wire()
        return planned

    monkeypatch.setattr(brick_shell, "plan", unplug_after_planning)

    result = server.move_motor(motor_port="B", duration_s=0.05, speed_pct=40)

    assert result["ok"] is False
    assert "outcome_unknown" not in result
