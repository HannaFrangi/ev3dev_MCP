"""Brick-side ev3dev2 helpers.

This module is intended to run on the EV3 (micropython or python3 + ev3dev2),
not on the host. The host SSH runner embeds this source and appends a
`run_action(...)` call. Prefer micropython on the brick for faster startup.

Target: MicroPython / Python 3.5+ (ev3dev stretch). Avoid f-strings, PEP604
unions, and `from __future__ import annotations`.
"""

# Port letter -> OUTPUT_* mapping resolved at call time so the module can be
# shipped as source without importing ev3dev2 on the Mac.


def _ports():
    from ev3dev2.motor import OUTPUT_A, OUTPUT_B, OUTPUT_C, OUTPUT_D

    return {
        "A": OUTPUT_A,
        "B": OUTPUT_B,
        "C": OUTPUT_C,
        "D": OUTPUT_D,
    }


def _tank(left_port, right_port):
    from ev3dev2.motor import MoveTank

    mapping = _ports()
    left = left_port.upper()
    right = right_port.upper()
    if left not in mapping or right not in mapping:
        raise ValueError(
            "Invalid motor ports: left={!r} right={!r}".format(left_port, right_port)
        )
    return MoveTank(mapping[left], mapping[right])


def move_forward(left_port="B", right_port="C", speed_pct=40, duration_s=1.0):
    from ev3dev2.motor import SpeedPercent

    tank = _tank(left_port, right_port)
    tank.on_for_seconds(SpeedPercent(-speed_pct), SpeedPercent(speed_pct), duration_s)


def move_backward(left_port="B", right_port="C", speed_pct=40, duration_s=1.0):
    from ev3dev2.motor import SpeedPercent

    tank = _tank(left_port, right_port)
    tank.on_for_seconds(SpeedPercent(speed_pct), SpeedPercent(-speed_pct), duration_s)


def turn_left(motor_port="C", speed_pct=40, duration_s=1.0):
    from ev3dev2.motor import SpeedPercent, MediumMotor

    mapping = _ports()
    port = motor_port.upper()
    if port not in mapping:
        raise ValueError("Invalid motor port: {!r}".format(motor_port))
    motor = MediumMotor(mapping[port])
    motor.on_for_seconds(SpeedPercent(-speed_pct), duration_s)


def turn_right(motor_port="C", speed_pct=40, duration_s=1.0):
    from ev3dev2.motor import SpeedPercent, MediumMotor

    mapping = _ports()
    port = motor_port.upper()
    if port not in mapping:
        raise ValueError("Invalid motor port: {!r}".format(motor_port))
    motor = MediumMotor(mapping[port])
    motor.on_for_seconds(SpeedPercent(speed_pct), duration_s)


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


def move_large_motor(motor_port="C", speed_pct=40, duration_s=1.0):
    from ev3dev2 import DeviceNotFound
    from ev3dev2.motor import SpeedPercent, LargeMotor

    mapping = _ports()
    port = motor_port.upper()
    if port not in mapping:
        raise ValueError("Invalid motor port: {!r}".format(motor_port))

    try:
        motor = LargeMotor(mapping[port])
        motor.on_for_seconds(SpeedPercent(speed_pct), duration_s)
    except DeviceNotFound:
        print("Motor not found: {}".format(motor_port))

def move_medium_motor(motor_port="C", speed_pct=40, duration_s=1.0):
    from ev3dev2 import DeviceNotFound
    from ev3dev2.motor import SpeedPercent, MediumMotor

    mapping = _ports()
    port = motor_port.upper()
    if port not in mapping:
        raise ValueError("Invalid motor port: {!r}".format(motor_port))

    try:
        motor = MediumMotor(mapping[port])
        motor.on_for_seconds(SpeedPercent(speed_pct), duration_s)
    except DeviceNotFound:
        print("Motor not found: {}".format(motor_port))


def calibrate_motor_position(motor_port="C"):
    """Reset the tacho encoder on a motor port so position reads as 0."""
    import json

    from ev3dev2 import DeviceNotFound
    from ev3dev2.motor import Motor

    mapping = _ports()
    port = motor_port.upper()
    if port not in mapping:
        raise ValueError("Invalid motor port: {!r}".format(motor_port))

    try:
        motor = Motor(mapping[port])
        before = motor.position
        motor.position = 0
        print(
            json.dumps(
                {
                    "motor_port": port,
                    "address": motor.address,
                    "position_before": before,
                    "position_after": motor.position,
                },
                sort_keys=True,
            )
        )
    except DeviceNotFound:
        print("Motor not found: {}".format(motor_port))


def list_connected_devices():
    """Print JSON of connected tacho motors and lego sensors to stdout."""
    import json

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
    "move_large_motor": move_large_motor,
    "move_medium_motor": move_medium_motor,
    "calibrate_motor_position": calibrate_motor_position,
    "list_connected_devices": list_connected_devices,
}


def run_action(action, params=None):
    """Dispatch used by the host when embedding this script over SSH."""
    if action not in _ACTIONS:
        raise ValueError("Unknown action: {!r}".format(action))
    kwargs = dict(params or {})
    _ACTIONS[action](**kwargs)
