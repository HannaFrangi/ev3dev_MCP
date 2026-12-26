"""Motor state lives in files, as it does in sysfs on the brick, so a motor keeps
running for its full time even if the process that started it is killed."""

import os
import time

from ev3dev2 import DeviceNotFound

OUTPUT_A, OUTPUT_B, OUTPUT_C, OUTPUT_D = ["ev3-ports:out" + port for port in "ABCD"]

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
        self._name = address.split(":")[-1]
        try:
            self.driver_name = self._read("driver")
        except FileNotFoundError:
            raise DeviceNotFound(address)
        if self._drivers and self.driver_name not in self._drivers:
            raise DeviceNotFound(address)

    def _read(self, attribute):
        with open(os.path.join(_ROOT, self._name + "." + attribute)) as f:
            return f.read()

    def _write(self, attribute, value):
        path = os.path.join(_ROOT, self._name + "." + attribute)
        scratch = "{}.{}".format(path, os.getpid())
        with open(scratch, "w") as f:
            f.write(str(value))
        os.replace(scratch, path)

    def _running(self):
        return time.time() < float(self._read("until"))

    @property
    def position(self):
        return int(self._read("position"))

    @position.setter
    def position(self, value):
        self._write("position", value)

    def run_timed(self, speed, seconds):
        self._write("speed", speed.percent)
        log("run " + self._name)
        self._write("until", time.time() + seconds)

    def wait_until_not_moving(self):
        while self._running():
            time.sleep(0.01)

    def on_for_seconds(self, speed, seconds):
        self.run_timed(speed, seconds)
        self.wait_until_not_moving()

    def off(self, brake=True):
        self._write("until", 0)
        log("off " + self._name)


class LargeMotor(Motor):
    _drivers = ("lego-ev3-l-motor", "lego-nxt-motor")


class MediumMotor(Motor):
    _drivers = ("lego-ev3-m-motor",)


class MoveTank:
    def __init__(self, left_motor_port, right_motor_port, motor_class=LargeMotor):
        self.motors = [motor_class(left_motor_port), motor_class(right_motor_port)]

    def on_for_seconds(self, left_speed, right_speed, seconds):
        for motor, speed in zip(self.motors, (left_speed, right_speed)):
            motor.run_timed(speed, seconds)
        for motor in self.motors:
            motor.wait_until_not_moving()

    def off(self, brake=True):
        for motor in self.motors:
            motor.off(brake=brake)


def list_motors():
    for name in sorted(os.listdir(_ROOT)):
        if name.endswith(".driver"):
            yield Motor("ev3-ports:" + name[: -len(".driver")])
