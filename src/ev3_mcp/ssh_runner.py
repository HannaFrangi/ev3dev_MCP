"""Persistent Paramiko SSH runner with dry-run, reconnect, and command lock."""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import paramiko

from ev3_mcp.config import Settings, load_settings

logger = logging.getLogger("ev3_mcp.ssh")

DRIVE_SCRIPT_PATH = Path(__file__).resolve().parent / "robot_scripts" / "drive.py"


def _remote_python_bootstrap(python_bin: str, tag: str | None = None) -> str:
    """Decode base64 on the brick, then exec.

    Avoids shell quoting/locale issues when shipping multi-line source over SSH.
    Defaults to micropython (faster load than CPython on EV3; same ev3dev2 API).
    A tag is added as a comment, which makes the process findable by command line.
    """
    comment = f"  # {tag}" if tag else ""
    return (
        f"{python_bin} -c "
        "'import base64,sys; exec(base64.b64decode(sys.stdin.read()).decode(\"utf-8\"))"
        f"{comment}'"
    )


# Drive tools that must serialize on the brick
DRIVE_ACTIONS = frozenset(
    {
        "move_forward",
        "move_backward",
        "turn_left",
        "turn_right",
        "move_motor",
    }
)


# Tags drive processes on the brick so `stop` can find and kill them. Killing them
# matters because a move that is still loading would otherwise start after the stop.
DRIVE_PROCESS_TAG = "ev3_mcp_drive"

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

    def _bootstrap(self, action: str) -> str:
        if action in DRIVE_ACTIONS:
            return _remote_python_bootstrap(self.settings.python_bin, DRIVE_PROCESS_TAG)
        bootstrap = _remote_python_bootstrap(self.settings.python_bin)
        if action == "stop":
            # The brackets keep the pattern from matching the shell that runs pkill.
            pattern = f"[{DRIVE_PROCESS_TAG[0]}]{DRIVE_PROCESS_TAG[1:]}"
            return f"pkill -f '{pattern}'; {bootstrap}"
        return bootstrap

    def _load_drive_source(self) -> str:
        return DRIVE_SCRIPT_PATH.read_text(encoding="utf-8")

    def build_remote_python(self, action: str, params: dict[str, Any]) -> str:
        """Build the full Python/MicroPython source that would run on the brick."""
        source = self._load_drive_source()
        # Append dispatch; params must be a literal-safe dict
        invoke = (
            "\n\n# --- MCP host invocation ---\n"
            f"run_action({action!r}, {params!r})\n"
        )
        return source + invoke

    def _encode_remote_payload(self, code: str) -> str:
        """ASCII base64 of UTF-8 source for the remote bootstrap."""
        return base64.b64encode(code.encode("utf-8")).decode("ascii")

    def _send(
        self, stdin: paramiko.ChannelStdinFile, code: str, lock_token: int | None
    ) -> bool:
        """Hand the script to the waiting process, unless stop came first.

        The process does nothing until it has the whole script. Checking and sending
        under the lock means stop either prevents the send or finds a process to kill.
        """
        with self._busy_lock:
            if lock_token is not None and self._lock_generation != lock_token:
                return False
            stdin.write(self._encode_remote_payload(code))
            stdin.channel.shutdown_write()
            return True

    def _run_remote(
        self, action: str, code: str, lock_token: int | None
    ) -> dict[str, Any]:
        """Run the script on the brick, reconnecting and retrying once if the link fails.

        A move is only retried if the script was never sent. After that the robot may
        already have moved, and sending it again could move it twice.
        """
        for retry_allowed in (True, False):
            self.ensure_connected()
            client = self._client
            may_have_run = False
            try:
                if client is None:
                    raise ConnectionError("SSH connection lost")
                stdin, stdout, stderr = client.exec_command(
                    self._bootstrap(action), timeout=60
                )
                may_have_run = True
                if not self._send(stdin, code, lock_token):
                    stdin.channel.close()
                    return self._stopped_result(action)
                out = stdout.read().decode("utf-8", errors="replace")
                err = stderr.read().decode("utf-8", errors="replace")
                exit_status = stdout.channel.recv_exit_status()
                if exit_status == NO_EXIT_STATUS:
                    raise ConnectionError(f"{action} ended without reporting a result")
                break
            except Exception as exc:
                if lock_token is not None and not self._owns_drive_lock(lock_token):
                    return self._stopped_result(action)
                self._discard_connection(client)
                self._last_error = str(exc) or type(exc).__name__
                if may_have_run and action in DRIVE_ACTIONS:
                    return self._outcome_unknown_result(action)
                if not retry_allowed:
                    raise

        if lock_token is not None and not self._owns_drive_lock(lock_token):
            return self._stopped_result(action)

        if exit_status != 0:
            self._last_error = err.strip() or f"remote {self.settings.python_bin} exited {exit_status}"
            return {
                "ok": False,
                "dry_run": False,
                "stdout": out,
                "stderr": err,
                "exit_status": exit_status,
                "error": self._last_error,
            }

        self._last_error = None
        return {
            "ok": True,
            "dry_run": False,
            "stdout": out,
            "stderr": err,
            "exit_status": exit_status,
        }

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
        """Run a named drive.py action on the brick (or dry-run).

        bypass_lock takes the drive lock from whoever holds it (used by stop).
        lock_token runs the action under a lock the caller already holds.
        """
        params = dict(params or {})
        code = self.build_remote_python(action, params)
        bootstrap = self._bootstrap(action)
        would_send = (
            f"{bootstrap}  # stdin: base64({len(code)} bytes source)\n"
            f"# decoded source begins\n{code}"
        )

        acquired: int | None = None
        if bypass_lock:
            acquired = self.preempt_drive_lock()
        elif lock_token is None and action in DRIVE_ACTIONS:
            acquired = lock_token = self.try_acquire_drive_lock()
            if acquired is None:
                raise RobotBusyError(BUSY_MESSAGE)

        try:
            if self.settings.dry_run:
                logger.info("[dry-run] would run action=%s params=%s", action, params)
                logger.info("[dry-run] remote command:\n%s", would_send)
                result: dict[str, Any] = {
                    "ok": True,
                    "dry_run": True,
                    "action": action,
                    "params": params,
                    "command": would_send,
                    "stdout": "",
                    "stderr": "",
                    "exit_status": 0,
                }
            else:
                result = self._run_remote(action, code, lock_token)
                if result["ok"] and action in DRIVE_ACTIONS:
                    result.update(json.loads(result["stdout"]))
                result["action"] = action
                result["params"] = params
                result["command"] = would_send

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
            "python_bin": self.settings.python_bin,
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
