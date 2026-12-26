"""Brick-side ev3dev2 helpers.

This module is intended to run on the EV3 (micropython or python3 + ev3dev2),
not on the host. The host SSH runner embeds this source and appends a
`run_action(...)` call. Prefer micropython on the brick for faster startup.

Target: MicroPython / Python 3.5+ (ev3dev stretch). Avoid f-strings, PEP604
unions, and `from __future__ import annotations`.
"""

# ev3dev2 is imported inside functions so the host can read this file without it.

import json
import sys

_KINDS = {
    "lego-ev3-l-motor": "large",
    "lego-nxt-motor": "large",
    "lego-ev3-m-motor": "medium",
}


class RobotError(Exception):
    """A problem with how the robot is wired. Reported without a traceback."""


def _connected():
    """Every motor plugged into ports A-D, by port letter."""
    from ev3dev2.motor import list_motors

    found = {}
    for motor in list_motors():
        name = motor.address.split(":")[-1]  # "ev3-ports:outA" -> "outA"
        if name in ("outA", "outB", "outC", "outD"):
            found[name[-1]] = motor
    return found


def _kind(motor):
    return _KINDS.get(motor.driver_name, motor.driver_name)


def _describe(connected):
    if not connected:
        return "nothing"
    return ", ".join(
        "{} ({})".format(port, _kind(connected[port])) for port in sorted(connected)
    )


def _motor_on(port, connected):
    if port not in connected:
        raise RobotError(
            "No motor on port {}. Connected motors: {}.".format(
                port, _describe(connected)
            )
        )
    return connected[port]


def _report(connected, ports):
    used = dict((port, _kind(connected[port])) for port in ports)
    print(json.dumps({"motors_used": used}))


def _run_one(connected, port, speed_pct, duration_s):
    from ev3dev2.motor import SpeedPercent

    motor = _motor_on(port, connected)
    motor.on_for_seconds(SpeedPercent(speed_pct), duration_s)
    _report(connected, [port])


def _drive_pair(connected, left_port, right_port):
    """The (left, right) ports that drive the robot, or None if that is not clear.

    The configured ports win if they hold the same kind of motor. Otherwise it is the
    only two large motors, with the lower letter on the left.
    """
    if left_port in connected and right_port in connected:
        if _kind(connected[left_port]) == _kind(connected[right_port]):
            return left_port, right_port
    large = [port for port in sorted(connected) if _kind(connected[port]) == "large"]
    return tuple(large) if len(large) == 2 else None


def _run_pair(connected, pair, left_speed, right_speed, duration_s):
    from ev3dev2.motor import Motor, MoveTank, SpeedPercent

    left, right = pair
    tank = MoveTank(
        connected[left].address, connected[right].address, motor_class=Motor
    )
    tank.on_for_seconds(SpeedPercent(left_speed), SpeedPercent(right_speed), duration_s)
    _report(connected, pair)


def _drive(left_port, right_port, left_speed, right_speed, duration_s):
    connected = _connected()
    pair = _drive_pair(connected, left_port, right_port)
    if pair is None:
        raise RobotError(
            "Can't tell which two motors drive the robot. Connected motors: {}. "
            "Plug matching motors into {} and {}, or have exactly two large "
            "motors.".format(_describe(connected), left_port, right_port)
        )
    _run_pair(connected, pair, left_speed, right_speed, duration_s)


# The drive motors are mounted mirrored: forward is left negative, right positive.


def move_forward(left_port, right_port, speed_pct, duration_s):
    _drive(left_port, right_port, -speed_pct, speed_pct, duration_s)


def move_backward(left_port, right_port, speed_pct, duration_s):
    _drive(left_port, right_port, speed_pct, -speed_pct, duration_s)


def _turn(direction, motor_port, left_port, right_port, speed_pct, duration_s):
    """Turn left (direction -1) or right (1).

    Uses the named motor, else the medium motor that steers, else both wheels.
    """
    connected = _connected()
    if motor_port is None:
        pair = _drive_pair(connected, left_port, right_port)
        steering = [
            port
            for port in sorted(connected)
            if _kind(connected[port]) == "medium" and port not in (pair or ())
        ]
        if pair and not steering:
            # Mirrored motors, so equal signs turn the wheels opposite ways.
            speed = -direction * speed_pct
            _run_pair(connected, pair, speed, speed, duration_s)
            return
        if len(steering) != 1:
            raise RobotError(
                "Can't tell which motor turns the robot. Connected motors: {}. "
                "Say which motor_port to use.".format(_describe(connected))
            )
        motor_port = steering[0]
    _run_one(connected, motor_port, direction * speed_pct, duration_s)


def turn_left(motor_port, left_port, right_port, speed_pct, duration_s):
    _turn(-1, motor_port, left_port, right_port, speed_pct, duration_s)


def turn_right(motor_port, left_port, right_port, speed_pct, duration_s):
    _turn(1, motor_port, left_port, right_port, speed_pct, duration_s)


def move_motor(motor_port, speed_pct, duration_s):
    """Run the motor on one port, whatever type it is."""
    _run_one(_connected(), motor_port, speed_pct, duration_s)


def stop():
    """Stop every connected motor, whatever its type or port."""
    from ev3dev2.motor import list_motors

    failed = []
    for motor in list_motors():
        try:
            motor.off(brake=True)
        except Exception as exc:
            failed.append("{}: {}".format(motor.address, exc))
    if failed:
        raise RuntimeError("Could not stop " + ", ".join(failed))


def beep():
    from ev3dev2.sound import Sound

    Sound().beep()


def calibrate_motor_position(motor_port):
    """Reset the tacho encoder on a motor port so position reads as 0."""
    motor = _motor_on(motor_port, _connected())
    before = motor.position
    motor.position = 0
    print(
        json.dumps(
            {
                "motor_port": motor_port,
                "address": motor.address,
                "position_before": before,
                "position_after": motor.position,
            }
        )
    )


def list_connected_devices():
    """Print JSON of connected tacho motors and lego sensors to stdout."""
    from ev3dev2.motor import list_motors
    from ev3dev2.sensor import list_sensors

    motors = []
    for motor in list_motors():
        motors.append(
            {
                "address": motor.address,
                "driver_name": motor.driver_name,
            }
        )

    sensors = []
    for sensor in list_sensors():
        sensors.append(
            {
                "address": sensor.address,
                "driver_name": sensor.driver_name,
                "mode": sensor.mode,
            }
        )

    print(json.dumps({"motors": motors, "sensors": sensors}, sort_keys=True))


_ACTIONS = {
    "move_forward": move_forward,
    "move_backward": move_backward,
    "turn_left": turn_left,
    "turn_right": turn_right,
    "stop": stop,
    "beep": beep,
    "move_motor": move_motor,
    "calibrate_motor_position": calibrate_motor_position,
    "list_connected_devices": list_connected_devices,
}


def run_action(action, params=None):
    """Dispatch used by the host when embedding this script over SSH."""
    if action not in _ACTIONS:
        raise ValueError("Unknown action: {!r}".format(action))
    kwargs = dict(params or {})
    try:
        _ACTIONS[action](**kwargs)
    except RobotError as exc:
        sys.stderr.write(str(exc))
        sys.exit(1)
