"""The hub as a Hyprland window: one resident hub in its own foot window, parked in special:perchd.

`perchd show` pokes the running hub over a unix socket ($XDG_RUNTIME_DIR/perchd.sock); the hub moves its
window to the active workspace and focuses it. q and a successful Enter park it again. Without a running
hub, `perchd show` opens one (visible) and `perchd start` opens one that parks itself.

The client side (sock_path .. client) uses the standard library only and imports nothing heavy, so
`perchd show` starts fast. The hub side (Hypr, Window, serve) runs inside the Textual app's event loop.
"""

import json
import os
import socket
import sys

APP_ID = "perchd"            # foot --app-id: the window's class in Hyprland
PARK = "special:perchd"      # the hidden workspace the hub waits in


def run_dir():
    return os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"


def sock_path():
    return os.path.join(run_dir(), "perchd.sock")


# ---------------------------------------------------------------- client side (must start fast)
def poke(cmd):
    """Send one command to the running window hub; its answer, or None when no hub runs."""
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect(sock_path())
        s.sendall(cmd.encode() + b"\n")
        out = b""
        while chunk := s.recv(4096):
            out += chunk
        s.close()
        return out.decode(errors="replace").strip()
    except OSError:
        return None


def running():
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(sock_path())
        s.close()
        return True
    except OSError:
        return False


def self_argv():
    """How to start this perchd again: the `perchd` script when that is what runs, else python -m perchd."""
    a0 = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    if os.path.basename(a0) == "perchd" and os.access(a0, os.X_OK):
        return [a0]
    return [sys.executable, "-m", "perchd"]


def foot_argv(park=False):
    return ["foot", f"--app-id={APP_ID}", f"--title={APP_ID}", "-e", *self_argv(), "--window",
            *(["--park"] if park else [])]


def spawn(park=False):
    """Open the window hub in a new foot window, detached; with `park` it hides itself once found."""
    import subprocess
    subprocess.Popen(foot_argv(park), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def client(cmd):
    """`perchd show` / `perchd start`: poke the running hub, or open one. Returns an exit code."""
    if cmd == "start":
        if not running():
            spawn(park=True)
        return 0
    if cmd == "show":
        if poke("show") is None:
            spawn()
        return 0
    if cmd == "stop":
        return 0 if poke("stop") is not None else 1
    raise ValueError(cmd)


# ---------------------------------------------------------------- hub side
class WindowError(Exception):
    pass


def lua_str(s):
    return json.dumps(str(s))  # a JSON string is a valid Lua string literal for these values


class Hypr:
    """Hyprland's request socket: one request per connection, the answer until EOF."""

    def __init__(self):
        sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
        self.available = bool(sig)
        self.path = os.path.join(run_dir(), "hypr", sig, ".socket.sock")

    async def req(self, msg):
        import asyncio
        try:
            r, w = await asyncio.wait_for(asyncio.open_unix_connection(self.path), 3)
            w.write(msg.encode())
            await w.drain()
            out = await asyncio.wait_for(r.read(), 3)
            w.close()
        except (OSError, asyncio.TimeoutError) as e:
            raise WindowError(f"hyprland: {e or 'timeout'}") from e
        return out.decode(errors="replace")

    async def j(self, what):
        try:
            return json.loads(await self.req("j/" + what))
        except ValueError:
            return {}

    async def dispatch(self, lua):
        out = (await self.req("dispatch " + lua)).strip()
        if out != "ok":
            raise WindowError(f"hyprland dispatch: {out[:200]}")


def ancestors(pid):
    """pid and the pids of its parents, up to init."""
    out = []
    while pid > 1 and pid not in out:
        out.append(pid)
        try:
            with open(f"/proc/{pid}/stat") as f:
                pid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return out


class Window:
    """The hub's own foot window in Hyprland: find it, show it on the active workspace, park it."""

    def __init__(self):
        self.hypr = Hypr()
        self.addr = None

    async def find(self, tries=60, wait=0.05):
        """The client of class perchd whose pid is an ancestor of this process (foot runs the hub)."""
        import asyncio
        if not self.hypr.available:
            return None
        mine = set(ancestors(os.getpid()))
        for _ in range(tries):
            try:
                for c in await self.hypr.j("clients") or []:
                    if c.get("class") == APP_ID and c.get("pid") in mine and c.get("address"):
                        self.addr = c["address"]
                        return self.addr
            except WindowError:
                pass
            await asyncio.sleep(wait)
        return None

    def _win(self):
        return lua_str("address:" + self.addr)

    async def show(self):
        """Move the window to the active workspace and focus it. Raises WindowError."""
        if not self.addr and not await self.find(tries=1):
            raise WindowError("own window not found")
        ws = await self.hypr.j("activeworkspace")
        target = ws.get("name") or str(ws.get("id", 1))
        await self.hypr.dispatch(f"hl.dsp.window.move({{ workspace = {lua_str(target)}, follow = false, "
                                 f"window = {self._win()} }})")
        await self.hypr.dispatch(f"hl.dsp.focus({{ window = {self._win()} }})")

    async def focus_class(self, cls):
        """Focus the first window of class `cls` (hc-tui after a jump). Raises WindowError."""
        for c in await self.hypr.j("clients") or []:
            if c.get("class") == cls and c.get("address"):
                return await self.hypr.dispatch(f"hl.dsp.focus({{ window = {lua_str('address:' + c['address'])} }})")
        raise WindowError(f"no {cls} window")

    async def park(self):
        """Move the window to special:perchd. Raises WindowError."""
        if not self.addr:
            raise WindowError("own window not found")
        await self.hypr.dispatch(f"hl.dsp.window.move({{ workspace = {lua_str(PARK)}, follow = false, "
                                 f"window = {self._win()} }})")


async def serve(on_cmd):
    """Listen on perchd.sock; `on_cmd(cmd)` (async) answers each one-line command. Returns the server."""
    import asyncio

    async def handle(reader, writer):
        try:
            cmd = (await reader.readline()).decode().strip()
            writer.write(((await on_cmd(cmd)) or "ok").encode() + b"\n")
            await writer.drain()
        except Exception as e:  # noqa: BLE001  one bad request must not stop the server
            try:
                writer.write(f"error {type(e).__name__}: {e}\n".encode())
            except Exception:  # noqa: BLE001
                pass
        writer.close()

    path = sock_path()
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    server = await asyncio.start_unix_server(handle, path)
    os.chmod(path, 0o600)
    return server
