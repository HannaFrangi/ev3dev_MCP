"""A failed request must not end the chat. Runs the real chat in a real terminal."""

import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs a Unix terminal")

SHORT_MOVE = ("move_forward", {"duration_s": 0.1})


def test_api_error_is_shown_and_the_chat_carries_on(model, chat):
    model.replies = [401, "Hello again."]

    chat.type("hello\r")
    chat.wait_for("scripted failure")
    chat.wait_for_prompt()
    assert "Traceback" not in chat.screen

    chat.type("hello?\r")
    chat.wait_for("Hello again.")


def test_history_is_still_valid_after_an_error_mid_request(brick, model, chat):
    model.replies = [[SHORT_MOVE], 401, "Ready."]
    chat.type("go\r")
    chat.wait_for("scripted failure")
    chat.wait_for_prompt()

    chat.type("ready?\r")
    chat.wait_for("Ready.")

    # Some models reject a history where a user message does not follow an assistant's.
    roles = [m["role"] for m in model.requests[-1]["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]


def test_tool_calls_run_even_if_the_provider_reports_a_normal_finish(
    brick, model, chat
):
    """Ignoring them would also leave a history that makes every later request fail."""
    model.finish_reason_for_tools = "stop"
    model.replies = [[SHORT_MOVE], "Moved."]

    chat.type("go\r")
    chat.wait_for("Moved.")

    assert sorted(brick.events()) == ["run outB", "run outC"]
