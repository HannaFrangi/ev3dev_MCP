"""Acts like one motor in ev3dev's /sys/class/tacho-motor."""

import os
import select
import threading
import time
from pathlib import Path

MAX_SPEEDS = {"lego-ev3-l-motor": 1050, "lego-ev3-m-motor": 1560, "lego-nxt-motor": 1020}


class FakeMotor:
    """`command` is a pipe so that, as in the real driver, each write acts once, in order.

    The motor runs its time by itself, whatever happens to the shell that started it.
    """

    def __init__(self, directory: Path, port: str, driver: str, log) -> None:
        self.port = port
        self.last_speed: int | None = None  # percent, signed
        self._directory = directory
        self._max_speed = MAX_SPEEDS[driver]
        self._log = log
        directory.mkdir(parents=True)
        for name, value in {
            "address": f"ev3-ports:out{port}",
            "driver_name": driver,
            "max_speed": self._max_speed,
            "position": 250,
            "speed_sp": 0,
            "time_sp": 0,
            "stop_action": "coast",
            "state": "",
        }.items():
            self._set(name, value)
        os.mkfifo(directory / "command")
        self._pipe = os.open(directory / "command", os.O_RDWR | os.O_NONBLOCK)
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()

    def moving(self) -> bool:
        return "running" in self._get("state")

    def unplug(self) -> None:
        os.write(self._pipe, b"unplug\n")
        self._thread.join()

    def _get(self, name: str) -> str:
        return (self._directory / name).read_text().strip()

    def _set(self, name: str, value) -> None:
        scratch = self._directory / f".{name}"
        scratch.write_text(f"{value}\n")
        scratch.replace(self._directory / name)

    def _work(self) -> None:
        ends_at = None
        while True:
            wait = None if ends_at is None else max(0, ends_at - time.time())
            if not select.select([self._pipe], [], [], wait)[0]:
                self._set("state", "holding")
                ends_at = None
                continue
            for command in os.read(self._pipe, 4096).decode().split():
                if command == "run-timed":
                    speed, seconds = int(self._get("speed_sp")), int(self._get("time_sp"))
                    self.last_speed = round(100 * speed / self._max_speed)
                    ends_at = time.time() + seconds / 1000
                    self._set("state", "running")
                    self._log(f"run out{self.port}")
                elif command == "stop":
                    ends_at = None
                    self._set("state", self._get("stop_action") + "ing")
                    self._log(f"off out{self.port}")
                elif command == "unplug":
                    os.close(self._pipe)
                    return
