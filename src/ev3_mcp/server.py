"""FastMCP stdio entrypoint — EV3 robot tools over persistent SSH."""

from __future__ import annotations

import functools
import json
import logging
from collections.abc import Callable
from typing import Any, Literal

import anyio.to_thread
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

from ev3_mcp.ssh_runner import BUSY_MESSAGE, RobotBusyError, get_runner

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("ev3_mcp")

mcp = FastMCP("EV3MCP", log_level="ERROR")


def _robot_tool(name: str, description: str) -> Callable[[Callable], Callable]:
    """Register a blocking function as a tool that runs in a worker thread.

    FastMCP runs plain functions on its event loop, so a five second move would keep
    the server from even reading a `stop` request until the move was over.
    """

    def register(function: Callable) -> Callable:
        @mcp.tool(name=name, description=description)
        @functools.wraps(function)
        async def run_in_thread(**arguments: Any) -> dict[str, Any]:
            return await anyio.to_thread.run_sync(
                functools.partial(function, **arguments)
            )

        return function

    return register


SequenceAction = Literal[
    "move_forward",
    "move_backward",
    "turn_left",
    "turn_right",
    "move_large_motor",
    "move_medium_motor",
    "calibrate_motor_position",
    "stop",
    "beep",
]

_TANK_ACTIONS = frozenset({"move_forward", "move_backward"})
_SINGLE_MOTOR_ACTIONS = frozenset(
    {"turn_left", "turn_right", "move_large_motor", "move_medium_motor"}
)


class SequenceStep(BaseModel):
    action: SequenceAction = Field(
        description=(
            "Action to run: move_forward, move_backward, turn_left, turn_right, "
            "move_large_motor, move_medium_motor, calibrate_motor_position, stop, beep"
        ),
    )
    duration_s: float | None = Field(
        default=None,
        description="Seconds for timed motion (clamped). Omit for stop/beep/calibrate.",
    )
    speed_pct: int | None = Field(
        default=None,
        description="Speed percent for motion actions (clamped). Omit when not needed.",
    )
    motor_port: str | None = Field(
        default=None,
        description="Port A–D for single-motor actions. Defaults to C when needed.",
    )


def _motion_params(
    speed_pct: float | int | None,
    duration_s: float | None,
) -> dict[str, Any]:
    settings = get_runner().settings
    return {
        "left_port": settings.left_motor,
        "right_port": settings.right_motor,
        "speed_pct": settings.clamp_speed(speed_pct),
        "duration_s": settings.clamp_duration(duration_s),
    }


def _single_motor_params(
    motor_port: str | None,
    speed_pct: float | int | None,
    duration_s: float | None,
    *,
    default_port: str = "C",
) -> dict[str, Any]:
    settings = get_runner().settings
    port = (motor_port or default_port).strip().upper()
    if port not in {"A", "B", "C", "D"}:
        raise ValueError(f"Invalid motor port: {motor_port!r}")
    return {
        "motor_port": port,
        "speed_pct": settings.clamp_speed(speed_pct),
        "duration_s": settings.clamp_duration(duration_s),
    }


def _params_for_step(step: SequenceStep) -> dict[str, Any]:
    action = step.action
    if action in _TANK_ACTIONS:
        return _motion_params(step.speed_pct, step.duration_s)
    if action in _SINGLE_MOTOR_ACTIONS:
        return _single_motor_params(step.motor_port, step.speed_pct, step.duration_s)
    if action == "calibrate_motor_position":
        port = (step.motor_port or "C").strip().upper()
        if port not in {"A", "B", "C", "D"}:
            raise ValueError(f"Invalid motor port: {step.motor_port!r}")
        return {"motor_port": port}
    if action in {"stop", "beep"}:
        return {}
    raise ValueError(f"Unsupported sequence action: {action!r}")


def _run_drive(action: str, params: dict[str, Any]) -> dict[str, Any]:
    runner = get_runner()
    try:
        return runner.run_action(action, params)
    except RobotBusyError as exc:
        return {
            "ok": False,
            "busy": True,
            "dry_run": runner.settings.dry_run,
            "action": action,
            "params": params,
            "error": str(exc),
        }


@_robot_tool(
    name="move_forward",
    description="Drive the EV3 tank motors forward for a timed duration at a given speed percent.",
)
def move_forward(
    duration_s: float | None = Field(
        default=None,
        description="Seconds to drive (clamped to configured max). Uses default if omitted.",
    ),
    speed_pct: int | None = Field(
        default=None,
        description="Speed percent 1–max (clamped). Uses default if omitted.",
    ),
) -> dict[str, Any]:
    return _run_drive("move_forward", _motion_params(speed_pct, duration_s))


@_robot_tool(
    name="run_sequence",
    description=(
        "Run multiple EV3 actions in order as one plan. Prefer this for complex tasks "
        "with several steps (e.g. move, turn, move, stop, beep). "
        "Each step waits for the previous one to finish. "
        "Calling stop cancels the steps that are left."
    ),
)
def run_sequence(
    steps: list[SequenceStep] = Field(
        description=(
            "Ordered list of steps. Example: "
            '[{"action":"move_forward","duration_s":10,"speed_pct":30},'
            '{"action":"turn_left"},'
            '{"action":"move_forward","duration_s":3},'
            '{"action":"stop"},{"action":"beep"}]'
        ),
    ),
    stop_on_error: bool = Field(
        default=True,
        description=(
            "If true, abort the remaining steps when one fails. Losing contact with "
            "the brick during a move always aborts them."
        ),
    ),
) -> dict[str, Any]:
    if not steps:
        return {"ok": False, "error": "steps must be a non-empty list", "results": []}

    # Hold the lock for the whole sequence so nothing else can move the robot between
    # steps, and so stop can cancel every step that is left by taking the lock.
    runner = get_runner()
    if steps[0].action == "stop":
        lock_token = runner.preempt_drive_lock()
    else:
        lock_token = runner.try_acquire_drive_lock()
        if lock_token is None:
            return {"ok": False, "busy": True, "error": BUSY_MESSAGE, "results": []}

    results: list[dict[str, Any]] = []
    try:
        for index, step in enumerate(steps):
            try:
                result = runner.run_action(
                    step.action, _params_for_step(step), lock_token=lock_token
                )
            except ValueError as exc:
                result = {
                    "ok": False,
                    "action": step.action,
                    "error": str(exc),
                }
            result["step_index"] = index
            results.append(result)

            must_end = result.get("stopped") or result.get("outcome_unknown")
            if must_end or (stop_on_error and not result.get("ok", False)):
                return {
                    "ok": False,
                    "stopped_at": index,
                    "completed": index,
                    "total": len(steps),
                    "results": results,
                }
    finally:
        runner.release_drive_lock(lock_token)

    return {
        "ok": all(r.get("ok", False) for r in results),
        "completed": len(results),
        "total": len(steps),
        "results": results,
    }


@_robot_tool(
    name="move_backward",
    description="Drive the EV3 tank motors backward for a timed duration at a given speed percent.",
)
def move_backward(
    duration_s: float | None = Field(
        default=None,
        description="Seconds to drive (clamped to configured max). Uses default if omitted.",
    ),
    speed_pct: int | None = Field(
        default=None,
        description="Speed percent 1–max (clamped). Uses default if omitted.",
    ),
) -> dict[str, Any]:
    return _run_drive("move_backward", _motion_params(speed_pct, duration_s))


@_robot_tool(
    name="turn_left",
    description="Turn left by running a medium motor in reverse for a timed duration.",
)
def turn_left(
    motor_port: str | None = Field(
        default=None,
        description="Motor port letter A–D. Defaults to C if omitted.",
    ),
    duration_s: float | None = Field(
        default=None,
        description="Seconds to turn (clamped to configured max). Uses default if omitted.",
    ),
    speed_pct: int | None = Field(
        default=None,
        description="Speed percent 1–max (clamped). Uses default if omitted.",
    ),
) -> dict[str, Any]:
    return _run_drive(
        "turn_left", _single_motor_params(motor_port, speed_pct, duration_s)
    )


@_robot_tool(
    name="turn_right",
    description="Turn right by running a medium motor forward for a timed duration.",
)
def turn_right(
    motor_port: str | None = Field(
        default=None,
        description="Motor port letter A–D. Defaults to C if omitted.",
    ),
    duration_s: float | None = Field(
        default=None,
        description="Seconds to turn (clamped to configured max). Uses default if omitted.",
    ),
    speed_pct: int | None = Field(
        default=None,
        description="Speed percent 1–max (clamped). Uses default if omitted.",
    ),
) -> dict[str, Any]:
    return _run_drive(
        "turn_right", _single_motor_params(motor_port, speed_pct, duration_s)
    )


@_robot_tool(
    name="move_large_motor",
    description="Run a large motor on a given port for a timed duration at a given speed percent.",
)
def move_large_motor(
    motor_port: str | None = Field(
        default=None,
        description="Motor port letter A–D. Defaults to C if omitted.",
    ),
    duration_s: float | None = Field(
        default=None,
        description="Seconds to run (clamped to configured max). Uses default if omitted.",
    ),
    speed_pct: int | None = Field(
        default=None,
        description="Speed percent 1–max (clamped). Uses default if omitted.",
    ),
) -> dict[str, Any]:
    return _run_drive(
        "move_large_motor",
        _single_motor_params(motor_port, speed_pct, duration_s),
    )


@_robot_tool(
    name="move_medium_motor",
    description="Run a medium motor on a given port for a timed duration at a given speed percent.",
)
def move_medium_motor(
    motor_port: str | None = Field(
        default=None,
        description="Motor port letter A–D. Defaults to C if omitted.",
    ),
    duration_s: float | None = Field(
        default=None,
        description="Seconds to run (clamped to configured max). Uses default if omitted.",
    ),
    speed_pct: int | None = Field(
        default=None,
        description="Speed percent 1–max (clamped). Uses default if omitted.",
    ),
) -> dict[str, Any]:
    return _run_drive(
        "move_medium_motor",
        _single_motor_params(motor_port, speed_pct, duration_s),
    )


@_robot_tool(
    name="calibrate_motor_position",
    description=(
        "Reset a motor's tacho encoder so its position reads as 0. "
        "Works with large or medium motors on the given port."
    ),
)
def calibrate_motor_position(
    motor_port: str | None = Field(
        default=None,
        description="Motor port letter A–D. Defaults to C if omitted.",
    ),
) -> dict[str, Any]:
    port = (motor_port or "C").strip().upper()
    if port not in {"A", "B", "C", "D"}:
        raise ValueError(f"Invalid motor port: {motor_port!r}")
    runner = get_runner()
    result = runner.run_action("calibrate_motor_position", {"motor_port": port})
    raw = (result.get("stdout") or "").strip()
    if result.get("ok") and raw and raw.startswith("{"):
        try:
            result["calibration"] = json.loads(raw)
        except json.JSONDecodeError:
            result["calibration"] = None
    else:
        result["calibration"] = None
    return result


@_robot_tool(
    name="stop",
    description=(
        "Immediately stop every motor, interrupting any move or sequence in progress."
    ),
)
def stop() -> dict[str, Any]:
    runner = get_runner()
    return runner.run_action("stop", bypass_lock=True)


@_robot_tool(
    name="beep",
    description="Play a short confirmation beep on the EV3 speaker.",
)
def beep() -> dict[str, Any]:
    runner = get_runner()
    return runner.run_action("beep", {})


@_robot_tool(
    name="list_connected_devices",
    description=(
        "List motors and sensors currently connected to the EV3 "
        "(port address, driver name; sensors also include mode)."
    ),
)
def list_connected_devices() -> dict[str, Any]:
    runner = get_runner()
    result = runner.run_action("list_connected_devices", {})
    raw = (result.get("stdout") or "").strip()
    if result.get("ok") and raw:
        try:
            result["devices"] = json.loads(raw)
        except json.JSONDecodeError:
            result["devices"] = None
    else:
        result["devices"] = None
    return result


@_robot_tool(
    name="robot_status",
    description="Report dry-run flag, SSH connection state, motor ports, busy flag, and last error.",
)
def robot_status() -> dict[str, Any]:
    return get_runner().status()


def _connect_at_startup() -> None:
    """Eager SSH connect when the MCP process starts (skipped in dry-run)."""
    runner = get_runner()
    settings = runner.settings
    if settings.dry_run:
        logger.info(
            "Startup: EV3_DRY_RUN=1 — skipping SSH to %s@%s",
            settings.user,
            settings.host,
        )
        return

    auth = "password" if settings.password else "key"
    logger.info(
        "Startup: connecting to %s@%s (auth=%s)",
        settings.user,
        settings.host,
        auth,
    )
    try:
        runner.connect()
        logger.info(
            "Startup: SSH ready — connected to %s@%s",
            settings.user,
            settings.host,
        )
    except Exception as exc:
        logger.error(
            "Startup: SSH connect failed for %s@%s: %s "
            "(server will still start; tools may retry)",
            settings.user,
            settings.host,
            exc,
        )


def main() -> None:
    _connect_at_startup()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
