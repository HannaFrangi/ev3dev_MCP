"""What to tell the brick: plain shell commands that use ev3dev's motor files.

ev3dev shows each motor as a folder of small files, so `echo run-timed >command` runs it.
The brick only needs its own shell. Everything that takes thinking, like choosing which
motors drive the robot, happens here on the host.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

SYSFS = "/sys/class"

# Starts the command line of every motor session so that `stop` can find and kill it.
DRIVE_PROCESS_TAG = "ev3_mcp_drive"

DRIVE_ACTIONS = frozenset(
    {"move_forward", "move_backward", "turn_left", "turn_right", "move_motor"}
)
# Actions that first list the motors, then wait to be told what to do with them.
MOTOR_ACTIONS = DRIVE_ACTIONS | {"calibrate_motor_position"}

_KINDS = {
    "lego-ev3-l-motor": "large",
    "lego-nxt-motor": "large",
    "lego-ev3-m-motor": "medium",
}

# A motor runs its time by itself, so wait_for polls until it is done or stuck. The first
# pause is there because a motor can take a moment to report that it is running.
#
# `read` fails if the link drops before the end of the line, so a line that was cut off is
# never run.
_MOTOR_SESSION = """
wait_for() {
  sleep 0.1 >/dev/null 2>&1
  for m; do
    while read -r state <$m/state; do
      case $state in
        *stalled*) break ;;
        *running*) sleep 0.05 >/dev/null 2>&1 ;;
        *) break ;;
      esac
    done
  done
}
for m in motor*; do
  [ -e $m/address ] || continue
  read -r address <$m/address
  read -r driver <$m/driver_name
  read -r max_speed <$m/max_speed
  echo "$m $address $driver $max_speed"
done
echo ready
read -r commands && eval "$commands"
"""

_LIST_DEVICES = """
for d in tacho-motor/motor* lego-sensor/sensor*; do
  [ -e $d/address ] || continue
  read -r address <$d/address
  read -r driver <$d/driver_name
  mode=
  [ ! -e $d/mode ] || read -r mode <$d/mode
  echo "${d%%/*} $address $driver $mode"
done
"""

# Motors are stopped first because that is quickest. Killing the sessions and stopping
# again covers a move that was just about to start. The brackets keep the pattern from
# matching the shell that runs pkill.
_STOP = """
halt() {
  failed=
  for m in motor*; do
    [ -e $m/command ] || continue
    echo hold >$m/stop_action
    echo stop >$m/command || failed=1
  done
}
halt
pkill -f '[%s]%s'
halt
[ -z "$failed" ]
"""


class WiringError(Exception):
    """What is plugged in does not fit what was asked for."""


@dataclass(frozen=True)
class Motor:
    name: str  # folder name, such as "motor0"
    port: str  # "A" to "D"
    address: str
    kind: str
    max_speed: int


def shell_command(action: str) -> str:
    """The command that starts an action on the brick."""
    if action in MOTOR_ACTIONS:
        return f": {DRIVE_PROCESS_TAG}\ncd {SYSFS}/tacho-motor 2>/dev/null{_MOTOR_SESSION}"
    if action == "stop":
        stop = _STOP % (DRIVE_PROCESS_TAG[0], DRIVE_PROCESS_TAG[1:])
        return f"cd {SYSFS}/tacho-motor 2>/dev/null{stop}"
    if action == "list_connected_devices":
        return f"cd {SYSFS}{_LIST_DEVICES}"
    if action == "beep":
        return "beep"
    raise ValueError(f"Unknown action: {action!r}")


def read_motors(lines: Iterable[str]) -> dict[str, Motor]:
    """Read the list a motor session starts with. Returns motors by port letter."""
    motors = {}
    for line in lines:
        if line.strip() == "ready":
            return motors
        name, address, driver, max_speed = line.split()
        _, _, port = address.rpartition(":out")  # "ev3-ports:outA" -> "A"
        if port in {"A", "B", "C", "D"}:
            kind = _KINDS.get(driver, driver)
            motors[port] = Motor(name, port, address, kind, int(max_speed))
    raise ConnectionError("SSH connection lost")


def read_devices(output: str) -> dict[str, list[dict[str, str]]]:
    devices: dict[str, list[dict[str, str]]] = {"motors": [], "sensors": []}
    for line in output.splitlines():
        group, address, driver, *mode = line.split()
        device = {"address": address, "driver_name": driver}
        if group == "tacho-motor":
            devices["motors"].append(device)
        else:
            devices["sensors"].append({**device, "mode": " ".join(mode)})
    return devices


def plan(
    action: str, params: dict[str, Any], motors: dict[str, Motor]
) -> tuple[str, list[Motor]]:
    """The commands that carry out an action, and the motors it uses."""
    if action == "calibrate_motor_position":
        motor = _motor_on(params["motor_port"], motors)
        position = f"{motor.name}/position"
        return (
            f"read -r before <{position} && echo 0 >{position} && "
            f'read -r after <{position} && echo "$before $after"'
        ), [motor]

    speeds = _speeds(action, params, motors)
    return _run_timed(speeds, params["duration_s"]), [motor for motor, _ in speeds]


def _run_timed(speeds: list[tuple[Motor, int]], duration_s: float) -> str:
    steps = []
    for motor, percent in speeds:
        steps += [
            f"echo hold >{motor.name}/stop_action",
            f"echo {round(motor.max_speed * percent / 100)} >{motor.name}/speed_sp",
            f"echo {int(duration_s * 1000)} >{motor.name}/time_sp",
        ]
    steps += [f"echo run-timed >{motor.name}/command" for motor, _ in speeds]
    steps.append("wait_for " + " ".join(motor.name for motor, _ in speeds))
    return " && ".join(steps)


def _speeds(
    action: str, params: dict[str, Any], motors: dict[str, Motor]
) -> list[tuple[Motor, int]]:
    """Which motors to run, each with a signed speed in percent."""
    speed = params["speed_pct"]
    if action == "move_motor":
        return [(_motor_on(params["motor_port"], motors), speed)]

    left_port, right_port = params["left_port"], params["right_port"]
    pair = _drive_pair(motors, left_port, right_port)

    # The drive motors are mounted mirrored: forward is left negative, right positive.
    if action in {"move_forward", "move_backward"}:
        if pair is None:
            raise WiringError(
                "Can't tell which two motors drive the robot. "
                f"Connected motors: {_describe(motors)}. Plug matching motors into "
                f"{left_port} and {right_port}, or have exactly two large motors."
            )
        left, right = pair
        forward = speed if action == "move_forward" else -speed
        return [(left, -forward), (right, forward)]

    # Turning uses the named motor, else the medium motor that steers, else both wheels.
    direction = -1 if action == "turn_left" else 1
    if params["motor_port"] is not None:
        return [(_motor_on(params["motor_port"], motors), direction * speed)]
    steering = [
        motor
        for motor in motors.values()
        if motor.kind == "medium" and motor not in (pair or ())
    ]
    if len(steering) == 1:
        return [(steering[0], direction * speed)]
    if pair and not steering:
        # Mirrored motors, so equal signs turn the wheels opposite ways.
        return [(motor, -direction * speed) for motor in pair]
    raise WiringError(
        "Can't tell which motor turns the robot. "
        f"Connected motors: {_describe(motors)}. Say which motor_port to use."
    )


def _drive_pair(
    motors: dict[str, Motor], left_port: str, right_port: str
) -> tuple[Motor, Motor] | None:
    """The left and right drive motors, or None if that is not clear.

    The configured ports win if they hold the same kind of motor. Otherwise it is the
    only two large motors, with the lower letter on the left.
    """
    left, right = motors.get(left_port), motors.get(right_port)
    if left and right and left.kind == right.kind:
        return left, right
    large = [motors[port] for port in sorted(motors) if motors[port].kind == "large"]
    return (large[0], large[1]) if len(large) == 2 else None


def _motor_on(port: str, motors: dict[str, Motor]) -> Motor:
    if port not in motors:
        raise WiringError(
            f"No motor on port {port}. Connected motors: {_describe(motors)}."
        )
    return motors[port]


def _describe(motors: dict[str, Motor]) -> str:
    if not motors:
        return "nothing"
    return ", ".join(f"{port} ({motors[port].kind})" for port in sorted(motors))
