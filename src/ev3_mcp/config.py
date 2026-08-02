"""Environment loading and safety-cap clamping for EV3 MCP."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _expand_path(raw: str | None, default: str) -> Path:
    value = raw if raw is not None and raw.strip() else default
    return Path(value).expanduser()


@dataclass(frozen=True)
class Settings:
    host: str
    user: str
    password: str | None  # primary auth; prefer over ssh_key_path
    ssh_key_path: Path  # optional fallback when password is unset
    dry_run: bool
    python_bin: str  # brick interpreter: micropython (faster) or python3
    left_motor: str
    right_motor: str
    default_speed: int
    max_speed: int
    default_duration: float
    max_duration: float

    def clamp_speed(self, speed_pct: float | int | None) -> int:
        if speed_pct is None:
            value = self.default_speed
        else:
            value = int(speed_pct)
        return max(1, min(value, self.max_speed))

    def clamp_duration(self, duration_s: float | None) -> float:
        if duration_s is None:
            value = self.default_duration
        else:
            value = float(duration_s)
        return max(0.05, min(value, self.max_duration))


def load_settings() -> Settings:
    password = os.getenv("EV3_PASSWORD")
    if password is not None and password.strip() == "":
        password = None

    python_bin = os.getenv("EV3_PYTHON_BIN", "micropython").strip() or "micropython"

    return Settings(
        host=os.getenv("EV3_HOST", "192.168.1.100").strip(),
        user=os.getenv("EV3_USER", "robot").strip(),
        password=password,
        ssh_key_path=_expand_path(os.getenv("EV3_SSH_KEY_PATH"), "~/.ssh/id_ev3"),
        dry_run=_env_bool("EV3_DRY_RUN", True),
        python_bin=python_bin,
        left_motor=os.getenv("EV3_LEFT_MOTOR", "B").strip().upper(),
        right_motor=os.getenv("EV3_RIGHT_MOTOR", "C").strip().upper(),
        default_speed=_env_int("EV3_DEFAULT_SPEED", 40),
        max_speed=_env_int("EV3_MAX_SPEED", 80),
        default_duration=_env_float("EV3_DEFAULT_DURATION", 1.0),
        max_duration=_env_float("EV3_MAX_DURATION", 5.0),
    )
