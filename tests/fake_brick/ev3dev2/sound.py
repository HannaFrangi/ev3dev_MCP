import time

from ev3dev2.motor import log


class Sound:
    def beep(self):
        log("beep")
        time.sleep(0.5)
