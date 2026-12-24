"""hop: an instant session switcher for hc-tui (herdr-core) on Hyprland.

One resident process runs inside its own foot window (app-id "hop"), parked in
the hidden workspace special:hop. Nothing starts when you press a key: Hyprland
binds poke the resident process over a unix socket, and it only shows itself.

  perchd hop step      Alt+Up/Down (non-consuming, so hc-tui still switches spaces):
                show the list while Alt is held
  perchd hop release   Alt was released: hide the list
  perchd hop pick      Alt+Space: show the list focused; a key or Enter jumps there
  perchd hop bar       waybar module: one JSON line per change (optional)
  perchd hop start     start the resident process if it is not running
  perchd hop stop      stop it
  perchd hop dump      print the current list as JSON (debugging)

Settings: ~/.config/hop/config.toml, read each time the list opens.
  start = "current"    Alt+Space starts on the space you are on (the default)
  start = "previous"   Alt+Space starts on the space you were on before (Enter swaps back)
  start = "waiting"    starts on a space waiting for you, else on the current one
"""

import os
import socket
import sys
import time

RUN = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
SOCK = os.path.join(RUN, "hop.sock")
STATE = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "hop")
PAD = 14  # foot padding in the hop window; fit() needs it to size the window


# ---------------------------------------------------------------- client side (must start fast)
def connect():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(SOCK)
    return s


def self_argv():
    """How to start this hop again: the `perchd` script when that is what runs, else python -m perchd."""
    a0 = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    if os.path.basename(a0) == "perchd" and os.access(a0, os.X_OK):
        return [a0, "hop"]
    return [sys.executable, "-m", "perchd", "hop"]


def spawn_daemon():
    """Open the resident foot window; it parks itself in special:hop."""
    import subprocess
    subprocess.Popen(["foot", "--app-id=hop", "--title=hop", "-o", f"pad={PAD}x{PAD}", "-e", *self_argv(), "daemon"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def running():
    try:
        connect().close()
        return True
    except OSError:
        return False


def client(cmd):
    if cmd == "start":
        if not running():
            spawn_daemon()
        return 0
    if cmd == "bar":
        return bar_client()
    try:
        s = connect()
    except OSError:
        if cmd in ("step", "release", "stop"):
            if cmd == "step":
                spawn_daemon()  # ready for next time
            return 0
        spawn_daemon()
        for _ in range(60):
            time.sleep(0.05)
            try:
                s = connect()
                break
            except OSError:
                pass
        else:
            print("hop: the resident process did not start", file=sys.stderr)
            return 1
    s.sendall((cmd + "\n").encode())
    if cmd == "dump":
        sys.stdout.write(s.makefile().read())
    s.close()
    return 0


def bar_client():
    """waybar custom module: relay the daemon's JSON lines; wait and retry while it is down."""
    idle = '{"text": "", "tooltip": "hop is not running"}'
    while True:
        try:
            s = connect()
            s.sendall(b"bar\n")
            for line in s.makefile():
                sys.stdout.write(line)
                sys.stdout.flush()
        except OSError:
            pass
        print(idle, flush=True)
        time.sleep(2)


def main(argv=None):
    """Entry point for `perchd hop`; `argv` is what follows "hop"."""
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else "help"
    if cmd in ("-h", "--help", "help"):
        print(__doc__.strip())
        return 0
    if cmd != "daemon":
        return client(cmd)
    from perchd import hopd  # the resident process, with its heavy imports

    hopd.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
