"""Runs the real ev3-chat for test_chat_ctrl_c.py. Arguments: the brick's SSH port and its
stand-in for /sys/class. With a third argument, "server", this is the MCP server instead,
which is how the chat starts it.
"""

import os
import sys


def run_server(port, sysfs):
    os.environ.update(
        EV3_DRY_RUN="0",
        EV3_HOST="127.0.0.1",
        EV3_USER="robot",
        EV3_PASSWORD="maker",
        EV3_LEFT_MOTOR="B",
        EV3_RIGHT_MOTOR="C",
        EV3_MAX_DURATION="5",
    )
    import paramiko

    connect = paramiko.SSHClient.connect
    paramiko.SSHClient.connect = lambda self, **kwargs: connect(
        self, port=port, **kwargs
    )
    from ev3_mcp import brick_shell
    from ev3_mcp.server import main

    # stop kills processes by tag, so test runs must not share one
    brick_shell.DRIVE_PROCESS_TAG = f"ev3_test_{port}"
    brick_shell.SYSFS = sysfs
    main()


def run_chat(port, sysfs):
    import fcntl
    import signal
    import termios

    fcntl.ioctl(0, termios.TIOCSCTTY, 0)  # make Ctrl+C in this terminal reach us
    # Tests run as a shell background job inherit "ignore Ctrl+C"; a terminal does not.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    from ev3_chat import main as chat

    command = [os.path.abspath(__file__), str(port), sysfs, "server"]
    chat._ev3_server_command = lambda: (sys.executable, command)
    sys.argv = sys.argv[:1]  # the chat treats its arguments as extra MCP servers
    chat.main()


if __name__ == "__main__":
    run = run_server if sys.argv[3:] == ["server"] else run_chat
    run(int(sys.argv[1]), sys.argv[2])
