"""A lost connection must never make the robot do the same move twice."""

import threading
import time

import paramiko
import pytest

from ev3_mcp import server

MOVE = {"left_port": "B", "right_port": "C", "speed_pct": 40, "duration_s": 0.3}


@pytest.fixture
def one_second_timeout(monkeypatch):
    exec_command = paramiko.SSHClient.exec_command
    monkeypatch.setattr(
        paramiko.SSHClient,
        "exec_command",
        lambda self, command, timeout: exec_command(self, command, timeout=1),
    )


def test_move_is_not_resent_when_the_brick_goes_silent(
    brick, runner, one_second_timeout
):
    brick.go_silent_on_next_command = True

    result = runner.run_action("move_forward", MOVE)

    assert brick.events().count("run outB") == 1
    assert result["ok"] is False
    assert result["outcome_unknown"] is True


def test_move_is_not_resent_when_the_link_drops_midway(brick, runner):
    results = []
    move = threading.Thread(
        target=lambda: results.append(runner.run_action("move_forward", MOVE))
    )
    move.start()
    while "run outC" not in brick.events():
        time.sleep(0.01)
    brick.drop_connections()
    move.join()

    assert brick.events().count("run outB") == 1
    assert results[0]["ok"] is False
    assert results[0]["outcome_unknown"] is True


def test_move_is_retried_when_it_never_reached_the_brick(brick, runner, monkeypatch):
    exec_command = paramiko.SSHClient.exec_command
    attempts = []

    def fail_first_time(self, *args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise paramiko.SSHException("SSH session not active")
        return exec_command(self, *args, **kwargs)

    monkeypatch.setattr(paramiko.SSHClient, "exec_command", fail_first_time)

    result = runner.run_action("move_forward", MOVE)

    assert result["ok"] is True
    assert brick.events().count("run outB") == 1


def test_move_is_retried_when_the_link_drops_before_it_was_sent(brick, runner):
    brick.drop_link_on_next_command = True

    result = runner.run_action("move_forward", MOVE)

    assert result["ok"] is True
    assert brick.events().count("run outB") == 1


def test_stop_is_resent_when_the_link_drops(brick, runner):
    brick.drop_link_after_next_command = True

    result = runner.run_action("stop", bypass_lock=True)

    assert result["ok"] is True
    assert "off outB" in brick.events()


def test_sequence_ends_when_a_move_may_not_have_run(brick, runner, one_second_timeout):
    brick.go_silent_on_next_command = True

    result = server.run_sequence(
        steps=[
            server.SequenceStep(action="move_forward", duration_s=0.3),
            server.SequenceStep(action="beep"),
        ],
        stop_on_error=False,
    )

    assert result["ok"] is False
    assert result["stopped_at"] == 0
    assert "beep" not in brick.events()
