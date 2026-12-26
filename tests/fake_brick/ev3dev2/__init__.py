"""Stand-in for the brick's ev3dev2 library. Only what drive.py uses."""

import os
import time


class DeviceNotFound(Exception):
    pass


def _import_slowly_if_asked():
    """The first process to import after `slow_next_import` waits, like a busy EV3."""
    path = os.path.join(os.environ["FAKE_BRICK_DIR"], "slow_next_import")
    try:
        with open(path) as f:
            seconds = float(f.read())
        os.remove(path)
    except FileNotFoundError:
        return
    time.sleep(seconds)


_import_slowly_if_asked()
