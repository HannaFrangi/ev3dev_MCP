"""Ctrl+C in ev3-chat stops the robot. Runs the real chat in a real terminal."""

import asyncio
import os
import signal
import sys
import time

import pytest

from chat_harness import wait_until
from ev3_chat.core.cli import CliApp

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs a Unix terminal")

CTRL_C = "\x03"
MOVE = ("move_forward", {"duration_s": 4})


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
