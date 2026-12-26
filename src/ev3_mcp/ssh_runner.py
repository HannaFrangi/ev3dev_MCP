"""Persistent Paramiko SSH runner with dry-run, reconnect, and command lock."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import paramiko

from ev3_mcp import brick_shell
from ev3_mcp.config import Settings, load_settings

logger = logging.getLogger("ev3_mcp.ssh")

BUSY_MESSAGE = (
    "Robot is busy with another drive command; retry after it finishes or call stop"
)

# What paramiko reports when a command ends without an exit status: the link was
# lost, or the process was killed.
NO_EXIT_STATUS = -1


class RobotBusyError(RuntimeError):
    """Raised when a drive command is rejected because another is in flight."""


class SSHRunner:
    """Owns one SSH session for the life of the MCP process."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        self._client: paramiko.SSHClient | None = None
        self._connected_at: float | None = None
        self._last_error: str | None = None
        self._busy = False
        self._lock_generation = 0
        self._busy_lock = threading.Lock()
        self._connect_lock = threading.Lock()

    # --- command lock -----------------------------------------------------

    def try_acquire_drive_lock(self) -> int | None:
        """Acquire the drive lock. Returns a generation token, or None if busy."""
        with self._busy_lock:
            if self._busy:
                return None
            self._busy = True
            self._lock_generation += 1
            return self._lock_generation

    def release_drive_lock(self, token: int) -> None:
        """Release only if this caller still owns the lock (stop may have taken it)."""
        with self._busy_lock:
            if self._busy and self._lock_generation == token:
                self._busy = False

    def preempt_drive_lock(self) -> int:
        """Take the drive lock from whoever holds it; their action counts as stopped."""
        with self._busy_lock:
            self._busy = True
            self._lock_generation += 1
            return self._lock_generation

    def _owns_drive_lock(self, token: int) -> bool:
        with self._busy_lock:
            return self._lock_generation == token

    @property
    def busy(self) -> bool:
        with self._busy_lock:
            return self._busy

    # --- connection -------------------------------------------------------

    @property
    def connected(self) -> bool:
        if self.settings.dry_run:
            return False
        client = self._client
        if client is None:
            return False
        transport = client.get_transport()
        return transport is not None and transport.is_active()

    def _open_client(self) -> paramiko.SSHClient:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        connect_kwargs: dict[str, Any] = {
            "hostname": self.settings.host,
            "username": self.settings.user,
            "timeout": 10,
            "allow_agent": False,
            "look_for_keys": False,
        }

        # Password is the primary auth path; key is optional fallback only.
        if self.settings.password:
            connect_kwargs["password"] = self.settings.password
            logger.info(
                "Connecting to %s@%s with password auth",
                self.settings.user,
                self.settings.host,
            )
            client.connect(**connect_kwargs)
            return client

        key_path = self.settings.ssh_key_path
        if key_path.is_file():
            connect_kwargs["key_filename"] = str(key_path)
            logger.info(
                "EV3_PASSWORD unset; connecting to %s@%s with key %s",
                self.settings.user,
                self.settings.host,
                key_path,
            )
            client.connect(**connect_kwargs)
            return client

        raise RuntimeError(
            "No SSH credentials configured: set EV3_PASSWORD "
            f"(preferred), or place a key at {key_path} (EV3_SSH_KEY_PATH)"
        )

    def connect(self) -> None:
        if self.settings.dry_run:
            logger.info(
                "EV3_DRY_RUN enabled; skipping SSH connect to %s@%s",
                self.settings.user,
                self.settings.host,
            )
            return
        with self._connect_lock:
            if self.connected:
                return
            self._close_unlocked()
            try:
                self._client = self._open_client()
                self._connected_at = time.time()
                self._last_error = None
                logger.info(
                    "SSH connected to %s@%s",
                    self.settings.user,
                    self.settings.host,
                )
            except Exception as exc:
                self._last_error = str(exc)
                self._client = None
                self._connected_at = None
                raise

    def _close_unlocked(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:  # noqa: BLE001 — best-effort close
                pass
            self._client = None
        self._connected_at = None

    def close(self) -> None:
        with self._connect_lock:
            self._close_unlocked()

    def ensure_connected(self) -> None:
        if self.settings.dry_run:
            return
        if not self.connected:
            self.connect()

    def _discard_connection(self, client: paramiko.SSHClient | None) -> None:
        """Drop a failed connection, unless another thread has already replaced it."""
        logger.warning("SSH connection lost")
        with self._connect_lock:
            if self._client is client:
                self._close_unlocked()

    # --- remote execution -------------------------------------------------

    def _send(
        self, stdin: paramiko.ChannelStdinFile, commands: str, lock_token: int | None
    ) -> bool:
        """Hand the commands to the waiting shell, unless stop came first.

        Checking and sending under the lock means stop either prevents the send or finds
        a process to kill.
        """
        with self._busy_lock:
            if lock_token is not None and self._lock_generation != lock_token:
                return False
            stdin.write(commands + "\n")
            stdin.channel.shutdown_write()
            return True

    def _run_remote(
        self, action: str, params: dict[str, Any], lock_token: int | None
    ) -> dict[str, Any]:
        """Run an action on the brick, reconnecting and retrying once if the link fails.

        A move is only retried if its commands were never sent. After that the robot may
        already have moved, and sending them again could move it twice.
        """
        for retry_allowed in (True, False):
            self.ensure_connected()
            client = self._client
            may_have_run = False
            try:
                if client is None:
                    raise ConnectionError("SSH connection lost")
                stdin, stdout, stderr = client.exec_command(
                    brick_shell.shell_command(action), timeout=60
                )
                commands, motors = "", []
                if action in brick_shell.MOTOR_ACTIONS:
                    connected = brick_shell.read_motors(stdout)
                    commands, motors = brick_shell.plan(action, params, connected)
                may_have_run = True
                if not self._send(stdin, commands, lock_token):
                    stdin.channel.close()
                    return self._stopped_result(action)
                out = stdout.read().decode("utf-8", errors="replace")
                err = stderr.read().decode("utf-8", errors="replace")
                exit_status = stdout.channel.recv_exit_status()
                if exit_status == NO_EXIT_STATUS:
                    raise ConnectionError(f"{action} ended without reporting a result")
                break
            except brick_shell.WiringError as exc:
                stdin.channel.close()
                return {"ok": False, "dry_run": False, "error": str(exc)}
            except Exception as exc:
                if lock_token is not None and not self._owns_drive_lock(lock_token):
                    return self._stopped_result(action)
                self._discard_connection(client)
                self._last_error = str(exc) or type(exc).__name__
                if may_have_run and action in brick_shell.DRIVE_ACTIONS:
                    return self._outcome_unknown_result(action)
                if not retry_allowed:
                    raise

        if lock_token is not None and not self._owns_drive_lock(lock_token):
            return self._stopped_result(action)

        if exit_status != 0:
            self._last_error = err.strip() or f"{action} exited with {exit_status}"
            return {"ok": False, "dry_run": False, "error": self._last_error}

        self._last_error = None
        result: dict[str, Any] = {"ok": True, "dry_run": False}
        if action in brick_shell.DRIVE_ACTIONS:
            result["motors_used"] = {motor.port: motor.kind for motor in motors}
        elif action == "calibrate_motor_position":
            before, after = out.split()
            result["calibration"] = {
                "motor_port": motors[0].port,
                "address": motors[0].address,
                "position_before": int(before),
                "position_after": int(after),
            }
        elif action == "list_connected_devices":
            result["devices"] = brick_shell.read_devices(out)
        return result

    @staticmethod
    def _stopped_result(action: str) -> dict[str, Any]:
        return {
            "ok": False,
            "dry_run": False,
            "stopped": True,
            "error": f"{action} was interrupted by stop",
        }

    def _outcome_unknown_result(self, action: str) -> dict[str, Any]:
        return {
            "ok": False,
            "dry_run": False,
            "outcome_unknown": True,
            "error": (
                f"Lost contact with the brick after sending {action} "
                f"({self._last_error}). It may have run, so it was not sent again. "
                "Check where the robot is before repeating it."
            ),
        }

    def run_action(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        bypass_lock: bool = False,
        lock_token: int | None = None,
    ) -> dict[str, Any]:
        """Run a named action on the brick (or dry-run).

        bypass_lock takes the drive lock from whoever holds it (used by stop).
        lock_token runs the action under a lock the caller already holds.
        """
        params = dict(params or {})
        acquired: int | None = None
        if bypass_lock:
            acquired = self.preempt_drive_lock()
        elif lock_token is None and action in brick_shell.DRIVE_ACTIONS:
            acquired = lock_token = self.try_acquire_drive_lock()
            if acquired is None:
                raise RobotBusyError(BUSY_MESSAGE)

        try:
            if self.settings.dry_run:
                logger.info("[dry-run] would run action=%s params=%s", action, params)
                logger.info(
                    "[dry-run] shell command:\n%s", brick_shell.shell_command(action)
                )
                result: dict[str, Any] = {
                    "ok": True,
                    "dry_run": True,
                    "action": action,
                    "params": params,
                }
            else:
                result = self._run_remote(action, params, lock_token)
                result["action"] = action
                result["params"] = params

            return result
        finally:
            if acquired is not None:
                self.release_drive_lock(acquired)

    def status(self) -> dict[str, Any]:
        dry = self.settings.dry_run
        connected = False if dry else self.connected
        uptime_s: float | None = None
        if connected and self._connected_at is not None:
            uptime_s = round(time.time() - self._connected_at, 2)

        if dry:
            auth_mode = "dry_run"
        elif self.settings.password:
            auth_mode = "password"
        elif self.settings.ssh_key_path.is_file():
            auth_mode = "key"
        else:
            auth_mode = "none"

        return {
            "dry_run": dry,
            "connected": connected,
            "host": self.settings.host,
            "user": self.settings.user,
            "auth_mode": auth_mode,
            "password_configured": bool(self.settings.password),
            "ssh_key_path": str(self.settings.ssh_key_path),
            "left_motor": self.settings.left_motor,
            "right_motor": self.settings.right_motor,
            "default_speed": self.settings.default_speed,
            "max_speed": self.settings.max_speed,
            "default_duration": self.settings.default_duration,
            "max_duration": self.settings.max_duration,
            "busy": self.busy,
            "last_error": None if dry else self._last_error,
            "connected_at": None if dry or not connected else self._connected_at,
            "uptime_s": None if dry else uptime_s,
        }


_runner: SSHRunner | None = None
_runner_lock = threading.Lock()


def get_runner() -> SSHRunner:
    global _runner
    with _runner_lock:
        if _runner is None:
            _runner = SSHRunner()
        return _runner
