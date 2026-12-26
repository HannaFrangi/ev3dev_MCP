"""Motor state lives in files, as it does in sysfs on the brick, so a motor keeps
running for its full time even if the process that started it is killed."""

import os
import time

from ev3dev2 import DeviceNotFound

OUTPUT_A, OUTPUT_B, OUTPUT_C, OUTPUT_D = "outA", "outB", "outC", "outD"

_ROOT = os.environ["FAKE_BRICK_DIR"]


def log(event):
    with open(os.path.join(_ROOT, "events"), "a") as f:
        f.write("{} {}\n".format(time.time(), event))


class SpeedPercent:
    def __init__(self, percent):
        self.percent = percent


class Motor:
    _drivers = None

    def __init__(self, address):
        self.address = address
        try:
            with open(os.path.join(_ROOT, address + ".driver")) as f:
                self.driver_name = f.read()
        except FileNotFoundError:
            raise DeviceNotFound(address)
        if self._drivers and self.driver_name not in self._drivers:
            raise DeviceNotFound(address)

    def _set_running_until(self, when):
        path = os.path.join(_ROOT, self.address + ".until")
        scratch = "{}.{}".format(path, os.getpid())
        with open(scratch, "w") as f:
            f.write(str(when))
        os.replace(scratch, path)

    def _running(self):
        with open(os.path.join(_ROOT, self.address + ".until")) as f:
            return time.time() < float(f.read())

    def run_timed(self, seconds):
        log("run " + self.address)
        self._set_running_until(time.time() + seconds)

    def wait_until_not_moving(self):
        while self._running():
            time.sleep(0.01)

    def on_for_seconds(self, speed, seconds):
        self.run_timed(seconds)
        self.wait_until_not_moving()

    def off(self, brake=True):
        self._set_running_until(0)
        log("off " + self.address)


class LargeMotor(Motor):
    _drivers = ("lego-ev3-l-motor", "lego-nxt-motor")


class MediumMotor(Motor):
    _drivers = ("lego-ev3-m-motor",)


class MoveTank:
    def __init__(self, left_motor_port, right_motor_port, motor_class=LargeMotor):
        self.motors = [motor_class(left_motor_port), motor_class(right_motor_port)]

    def on_for_seconds(self, left_speed, right_speed, seconds):
        for motor in self.motors:
            motor.run_timed(seconds)
        for motor in self.motors:
            motor.wait_until_not_moving()

    def off(self, brake=True):
        for motor in self.motors:
            motor.off(brake=brake)


def list_motors():
    for name in sorted(os.listdir(_ROOT)):
        if name.endswith(".driver"):
            yield Motor(name[: -len(".driver")])
