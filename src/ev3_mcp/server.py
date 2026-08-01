"""FastMCP stdio entrypoint — EV3 robot tools over persistent SSH."""

from __future__ import annotations

import json
import logging
from typing import Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from ev3_mcp.ssh_runner import RobotBusyError, get_runner

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("ev3_mcp")

mcp = FastMCP("EV3MCP", log_level="ERROR")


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


def _stop_params() -> dict[str, Any]:
    settings = get_runner().settings
    return {
        "left_port": settings.left_motor,
        "right_port": settings.right_motor,
    }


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


@mcp.tool(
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


@mcp.tool(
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


@mcp.tool(
    name="turn_left",
    description="Differential turn left (left motor reverse, right forward) for a timed duration.",
)
def turn_left(
    duration_s: float | None = Field(
        default=None,
        description="Seconds to turn (clamped to configured max). Uses default if omitted.",
    ),
    speed_pct: int | None = Field(
        default=None,
        description="Speed percent 1–max (clamped). Uses default if omitted.",
    ),
) -> dict[str, Any]:
    return _run_drive("turn_left", _motion_params(speed_pct, duration_s))


@mcp.tool(
    name="turn_right",
    description="Differential turn right (left motor forward, right reverse) for a timed duration.",
)
def turn_right(
    duration_s: float | None = Field(
        default=None,
        description="Seconds to turn (clamped to configured max). Uses default if omitted.",
    ),
    speed_pct: int | None = Field(
        default=None,
        description="Speed percent 1–max (clamped). Uses default if omitted.",
    ),
) -> dict[str, Any]:
    return _run_drive("turn_right", _motion_params(speed_pct, duration_s))


@mcp.tool(
    name="stop",
    description="Immediately stop both drive motors. Bypasses the command lock (safety fast path).",
)
def stop() -> dict[str, Any]:
    runner = get_runner()
    return runner.run_action("stop", _stop_params(), bypass_lock=True)


@mcp.tool(
    name="beep",
    description="Play a short confirmation beep on the EV3 speaker.",
)
def beep() -> dict[str, Any]:
    runner = get_runner()
    return runner.run_action("beep", {})


@mcp.tool(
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


@mcp.tool(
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
