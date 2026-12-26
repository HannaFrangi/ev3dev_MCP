"""Motor actions work out what is plugged in and act on that."""

import pytest

from conftest import LARGE, MEDIUM, NXT, run_with_client

pytestmark = pytest.mark.usefixtures("runner")


def call(tool, **arguments):
    """Call one MCP tool. Moves are kept short and at 40% so speeds are easy to read."""
    results = []

    async def scenario(call_tool):
        results.append(await call_tool(tool, **arguments))

    run_with_client(scenario)
    return results[0]


def drive(tool, **arguments):
    return call(tool, duration_s=0.05, speed_pct=40, **arguments)


@pytest.mark.parametrize("driver", [LARGE, MEDIUM, NXT])
def test_move_motor_runs_whatever_type_is_plugged_in(brick, driver):
    brick.wire(A=driver, B=LARGE, C=LARGE)

    result = drive("move_motor", motor_port="a")

    assert result["ok"] is True
    assert brick.speeds() == {"A": 40}


def test_move_motor_on_an_empty_port_says_what_is_connected(brick):
    brick.wire(B=LARGE, D=MEDIUM)

    result = drive("move_motor", motor_port="A")

    assert result["ok"] is False
    assert "port A" in result["error"]
    assert "B (large), D (medium)" in result["error"]
    assert "Traceback" not in result["error"]
    assert brick.speeds() == {}


def test_driving_finds_the_two_large_motors(brick):
    brick.wire(A=LARGE, C=MEDIUM, D=LARGE)

    assert drive("move_forward")["ok"] is True

    assert brick.speeds() == {"A": -40, "D": 40}


def test_driving_prefers_the_configured_ports(brick):
    brick.wire(A=LARGE, B=LARGE, C=LARGE, D=LARGE)

    assert drive("move_backward")["ok"] is True

    assert brick.speeds() == {"B": 40, "C": -40}


@pytest.mark.parametrize(
    "wiring, listed",
    [
        ({"B": LARGE, "C": MEDIUM}, "B (large), C (medium)"),
        ({"A": LARGE, "C": LARGE, "D": LARGE}, "A (large), C (large), D (large)"),
        ({}, "nothing"),
    ],
)
def test_driving_refuses_to_guess(brick, wiring, listed):
    brick.wire(**wiring)

    result = drive("move_forward")

    assert result["ok"] is False
    assert listed in result["error"]
    assert brick.speeds() == {}


@pytest.mark.parametrize("tool, speed", [("turn_left", -40), ("turn_right", 40)])
def test_turning_uses_the_medium_motor_if_there_is_one(brick, tool, speed):
    brick.wire(A=MEDIUM, B=LARGE, C=LARGE)

    assert drive(tool)["ok"] is True

    assert brick.speeds() == {"A": speed}


@pytest.mark.parametrize(
    "tool, speeds",
    [
        # Forward is left -40, right +40, so equal signs turn the wheels opposite ways.
        ("turn_left", {"B": 40, "C": 40}),
        ("turn_right", {"B": -40, "C": -40}),
    ],
)
def test_turning_uses_the_wheels_if_there_is_no_medium_motor(brick, tool, speeds):
    brick.wire(B=LARGE, C=LARGE)

    assert drive(tool)["ok"] is True

    assert brick.speeds() == speeds


def test_medium_drive_motors_are_not_mistaken_for_steering(brick):
    brick.wire(B=MEDIUM, C=MEDIUM)

    assert drive("turn_left")["ok"] is True

    assert brick.speeds() == {"B": 40, "C": 40}


def test_turning_refuses_to_guess_between_two_medium_motors(brick):
    brick.wire(A=MEDIUM, B=LARGE, C=LARGE, D=MEDIUM)

    result = drive("turn_left")

    assert result["ok"] is False
    assert "A (medium), B (large), C (large), D (medium)" in result["error"]
    assert brick.speeds() == {}


def test_turning_a_named_port_uses_only_that_motor(brick):
    brick.wire(A=MEDIUM, B=LARGE, C=LARGE)

    assert drive("turn_left", motor_port="B")["ok"] is True

    assert brick.speeds() == {"B": -40}


def test_result_names_the_motors_that_were_used(brick):
    brick.wire(A=LARGE, D=LARGE)

    result = drive("move_forward")

    assert result["motors_used"] == {"A": "large", "D": "large"}


def test_connected_devices_are_listed(brick):
    brick.wire(A=MEDIUM)
    brick.plug_in_sensor(2, "lego-ev3-touch", "TOUCH")

    result = call("list_connected_devices")

    assert result["devices"] == {
        "motors": [{"address": "ev3-ports:outA", "driver_name": "lego-ev3-m-motor"}],
        "sensors": [
            {
                "address": "ev3-ports:in2",
                "driver_name": "lego-ev3-touch",
                "mode": "TOUCH",
            }
        ],
    }


def test_calibrating_an_empty_port_fails(brick):
    brick.wire(B=LARGE)

    result = call("calibrate_motor_position", motor_port="C")

    assert result["ok"] is False
    assert "port C" in result["error"]


def test_calibrating_resets_the_position(brick):
    brick.wire(D=MEDIUM)

    result = call("calibrate_motor_position", motor_port="D")

    assert result["calibration"]["position_before"] == 250
    assert result["calibration"]["position_after"] == 0


def test_sequence_can_mix_motors_and_reports_a_missing_port(brick):
    brick.wire(A=MEDIUM, B=LARGE, C=LARGE)

    result = call(
        "run_sequence",
        steps=[
            {"action": "move_motor", "motor_port": "A", "duration_s": 0.05},
            {"action": "move_motor", "duration_s": 0.05},
        ],
    )

    assert result["results"][0]["ok"] is True
    assert result["stopped_at"] == 1
    assert "motor_port" in result["results"][1]["error"]
