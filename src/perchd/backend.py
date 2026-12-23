"""Terminal-session backend for the hub: hc (herdr-core, the core behind hc-tui).

All calls go through the configurable `hc_cmd`. Reads and the hc-tui
document use `hc connect` (JSON-RPC over stdin/stdout); attach uses the CLI.

`terminal.list` returns the terminals of every machine the core knows. A
local terminal has an address like `t7`; a remote one `server1/t7`, where
`server1` is the hc machine name. The hub matches that name to the host name in
hosts.toml, so the two must be the same.

The hub's projects are folders (the git root of a terminal's cwd). hc-tui
spaces (terminals with the same `herdr.space` label on one machine) only
decide where a new terminal opens. Focus, new tabs and new spaces are written to the hc-tui layout
document the way hc-tui writes them (see hcdoc.py); hc-tui follows a new
`focus` in the document.
"""

import asyncio
import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime

from perchd import harness, hcdoc

# hc status words (hc-tui crates/hc-tui/src/chrome/status.rs) -> hub states.
# done/ready/finished = the agent finished its turn and sits at its prompt.
LIVE_STATES = {"working": "working", "blocked": "waiting", "error": "waiting",
               "done": "idle", "ready": "idle", "finished": "idle", "idle": "idle"}
SHELLS = ("bash", "zsh", "sh", "fish", "nu", "dash")  # hc reports a plain shell as agent "bash" etc.


def waits_on_review(t):
    """True when an agent's turn is over and only its `just-doc --wait` runs: it waits for you.

    Claude Code reports "working" with "N shell(s) still running" while a background job
    runs after its turn; just-doc labels the terminal `just-doc=waiting` during --wait.
    """
    msg = ((t.get("status") or {}).get("msg") or "")
    return (t.get("labels") or {}).get("just-doc") == "waiting" and "still running" in msg


def _log(argv, rc, text):
    """Append a write call (run, attach) and its answer to state/hc.log, for debugging jumps."""
    from perchd import core
    try:
        with open(core.state("hc.log"), "a") as f:
            f.write(f"{time.strftime('%F %T')} rc={rc} {shlex.join(argv)}\n  {text.strip()[:500]}\n")
    except OSError:
        pass


class BackendError(Exception):
    """A backend call failed; the message is shown to the user."""


PROCS: set = set()  # running hc subprocesses, killed when the hub quits


def kill_all():
    """Kill every hc subprocess the hub started and has not finished (quit must not wait)."""
    for p in list(PROCS):
        try:
            p.kill()
        except (ProcessLookupError, OSError):
            pass
    PROCS.clear()


def _backup(value, version):
    """Save the document before a write: state/hc-doc-backups/<timestamp>.json, the last 20 kept."""
    from perchd import core
    d = core.state("hc-doc-backups")
    d.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S.%f")
    (d / f"{stamp}.json").write_text(json.dumps({"version": version, "value": value}))
    for old in sorted(d.glob("*.json"))[:-20]:
        old.unlink(missing_ok=True)


class Conn:
    """One `hc connect` session: hello, then JSON-RPC calls, one line each way."""

    def __init__(self, cmd):
        self.cmd, self.proc, self.n, self.methods = cmd, None, 0, set()

    async def __aenter__(self):
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *self.cmd, "connect", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=1 << 24)
        except OSError as e:
            raise BackendError(f"hc connect: {e}") from e
        PROCS.add(self.proc)
        hello = await self.call("hello", {"generation": 1})
        self.methods = set(hello.get("methods", []))
        return self

    async def __aexit__(self, *exc):
        p = self.proc
        try:
            p.stdin.close()
            await asyncio.wait_for(p.wait(), 2)
        except (asyncio.TimeoutError, OSError, ConnectionError):
            p.kill()
        finally:
            PROCS.discard(p)

    async def call(self, method, params=None, timeout=10):
        """Return the result; raise RpcError (with .kind) on an error answer."""
        self.n += 1
        msg = {"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}
        try:
            self.proc.stdin.write((json.dumps(msg) + "\n").encode())
            await self.proc.stdin.drain()
            while True:
                line = await asyncio.wait_for(self.proc.stdout.readline(), timeout)
                if not line:
                    raise BackendError(f"hc connect closed during {method}")
                d = json.loads(line)
                if d.get("id") == self.n:
                    break
        except (asyncio.TimeoutError, OSError, ConnectionError, ValueError) as e:
            raise BackendError(f"hc {method}: {type(e).__name__} {e}") from e
        if "error" in d:
            err = d["error"]
            raise RpcError((err.get("data") or {}).get("kind"), f"hc {method}: {err.get('message')}")
        return d.get("result")

    def need(self, *methods):
        missing = [m for m in methods if m not in self.methods]
        if missing:
            raise BackendError(f"core does not offer {', '.join(missing)}")


class RpcError(BackendError):
    """An error answer from the core; `kind` is its data.kind (e.g. 'conflict')."""

    def __init__(self, kind, msg):
        super().__init__(msg)
        self.kind = kind


def is_opaque(label):
    """An id, not a name: 32 hex digits, or `sp`/`tb` + 32 hex digits (hc-tui and herdr-app ids)."""
    return bool(re.fullmatch(r"(sp|tb)?[0-9a-f]{32}", label or ""))


def term_cwd(t):
    """Folder a terminal works in: the `claude.cwd` label, else the foreground program's cwd, else the
    terminal's own (start) cwd. A session started from another folder's terminal belongs to its own folder."""
    labels = t.get("labels") or {}
    return labels.get("claude.cwd") or (t.get("foreground") or {}).get("cwd") or t.get("cwd") or ""


def session_of(t, name, ids):
    """Session id of the agent in terminal `t` (harness `name`).

    `ids` is its machine's `perchd live-ids` map {pid: {harness, session_id, ppids}}, None when that
    perchd is too old or did not answer. The map names what the process works on now: the foreground
    process, or its one child in the map (`cswap run` starts claude as a child). Then the
    `claude.session` label. The `--resume ID` of the command line only without a map (it is stale
    after /clear or /resume, and bare `claude` has none).
    """
    fg = t.get("foreground") or {}
    pid = str(fg.get("pid") or "")
    hit = (ids or {}).get(pid)
    if hit is None and ids and pid:
        kids = [v for v in ids.values() if pid in (v.get("ppids") or [])]
        hit = kids[0] if len(kids) == 1 else None
    if hit and hit.get("harness") == name:
        return hit.get("session_id")
    sid = (t.get("labels") or {}).get("claude.session")
    if sid or not name or ids is not None:
        return sid
    return harness.get(name).argv_session(fg.get("argv") or t.get("argv"))


def agent_of(t, ids=None):
    """Hub row of a live agent terminal, or None for a shell or another program without a status.

    `harness` comes from hc's status app (`claude-code`, `antigravity`), else the foreground
    program; `session_id` from `ids` (see session_of).
    """
    st = t.get("status") or {}
    if not st.get("app") or t.get("state", "live") != "live":
        return None
    labels = t.get("labels") or {}
    state = LIVE_STATES.get(st.get("state"), "idle")
    if state == "working" and waits_on_review(t):
        state = "waiting"
    fg = t.get("foreground") or {}
    argv0 = (fg.get("argv") or [fg.get("name") or ""])[0]
    name = harness.of_terminal(st.get("app"), argv0)
    return {"target": t["address"], "machine": hcdoc.machine_of(t["address"]), "agent": st["app"],
            "harness": name or st["app"], "cwd": term_cwd(t), "status": st.get("state", "unknown"),
            "state": state, "session_id": session_of(t, name, ids),
            "title": t.get("title") or labels.get("where") or "", "msg": st.get("msg") or "",
            "turn": t.get("turn"), "space": labels.get("herdr.space")}


def is_home(path):
    """True for a home directory: this user's, or /home/NAME or /root on another machine."""
    import os
    return path == os.path.expanduser("~") or bool(re.fullmatch(r"/home/[^/]+|/root", path.rstrip("/")))


def folder_key(machine, path):
    """Hub key of a project folder: 'local:/path' or 'server1:/path'."""
    return f"{machine or 'local'}:{path}"


# Terminals that only host a client UI (an hc-tui popup, the resident perchd hub): not part of any project.
UI_LABELS = {"hc-tui.popup": "1", "perchd.hub": "1"}


def is_ui_terminal(t):
    """True for a terminal that hosts a client UI, such as the hub's own hc-tui popup."""
    labels = t.get("labels") or {}
    return any(labels.get(k) == v for k, v in UI_LABELS.items())


def folders_of(snap, root_of, ids_of=lambda machine: None):
    """Live project folders on every machine: [{key, machine, path, name, agents, shells (addresses of terminals without an agent), terminals, spaces}].

    A terminal belongs to the folder `root_of(machine, term_cwd(t))` (the git
    root on that machine, or the cwd), whatever hc-tui space it sits in or
    folder it started in. `ids_of(machine)` gives that machine's live-ids map (see agent_of). `spaces` counts the
    folder's terminals per raw `herdr.space` label, so the most common one is
    where a new tab for the folder goes.
    """
    groups = {}
    for t in snap.get("terminals", []):
        if t.get("state") == "finished" or is_ui_terminal(t):
            continue
        machine = hcdoc.machine_of(t["address"])
        cwd = term_cwd(t)
        if not cwd:
            continue
        rr = ((t.get("repository") or {}).get("checkout") or {}).get("repo_root")  # of the start cwd
        root = rr if rr and (cwd == rr or cwd.startswith(rr.rstrip("/") + "/")) else root_of(machine, cwd)
        groups.setdefault((machine, root), []).append(t)
    out = []
    for (machine, root), ts in groups.items():
        spaces = Counter(r for t in ts if (r := (t.get("labels") or {}).get("herdr.space")) is not None)
        out.append({"key": folder_key(machine, root), "machine": machine, "path": root,
                    "name": "~ (home)" if is_home(root) else root.rstrip("/").rsplit("/", 1)[-1] or root,
                    "agents": [a for t in ts if (a := agent_of(t, ids_of(machine)))],
                    "shells": [t["address"] for t in ts if not agent_of(t)], "terminals": len(ts), "spaces": dict(spaces)})
    return out


def live_spaces(snap):
    """{(machine, raw herdr.space)} of every space with a live terminal."""
    return {(hcdoc.machine_of(t["address"]), r) for t in snap.get("terminals", [])
            if t.get("state") != "finished" and (r := (t.get("labels") or {}).get("herdr.space")) is not None}


class HcBackend:
    """hc through `hc connect` and its CLI. A machine is None for this machine or an hc machine name."""

    name = "hc"
    TRIES = 8  # rpc.rs `update`: CAS retries on a version conflict

    CLIENTS = ("auto", "hc-tui", "herdr-app", "attach")

    def __init__(self, cmd="hc", app_cmd="herdr-app", client="auto"):
        self.cmd = shlex.split(cmd)
        self.app_cmd = shlex.split(app_cmd)
        self.client_setting = client if client in self.CLIENTS else "auto"
        self._app_seen = (0.0, False)  # (monotonic time, a herdr app window answers)
        # set by an hc-tui popup hub: hc-tui drops focus requests while a popup is open, so send them
        # from a detached child once this process (and with it the popup) is gone
        self.defer_focus = False

    def conn(self):
        return Conn(self.cmd)

    async def _call(self, *args, timeout=8, log=False):
        argv = [*self.cmd, *args]
        p = None
        try:
            p = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL,
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            PROCS.add(p)
            out, err = await asyncio.wait_for(p.communicate(), timeout)
        except (OSError, asyncio.TimeoutError) as e:
            _log(argv, None, str(e)) if log else None
            raise BackendError(f"hc {args[0]}: {e or 'timeout'}") from e
        finally:
            PROCS.discard(p)
        text = out.decode(errors="replace")
        if log:
            _log(argv, p.returncode, text + err.decode(errors="replace"))
        if p.returncode != 0:
            raise BackendError(f"hc {args[0]}: {(err or out).decode(errors='replace').strip()[:200]}")
        return text

    # ------------------------------------------------------------ reads
    async def snapshot(self):
        """Every terminal (all machines, with labels), the hc-tui document and each machine's herdr-app document."""
        async with self.conn() as c:
            terms = (await c.call("terminal.list", {}))["terminals"]
            doc = (await c.call("doc.get", {"name": "hc-tui"}) or {}).get("value")
            apps = {}
            for m in sorted({hcdoc.machine_of(t["address"]) or "" for t in terms}):
                try:
                    r = await c.call("doc.get", {"name": "herdr-app", **({"on": m} if m else {})}, timeout=4)
                    apps[m] = (r or {}).get("value")
                except BackendError:
                    pass
        return {"terminals": terms, "doc": doc, "apps": apps}

    async def read(self, target, lines=20):
        """Screen and the last `lines` lines of history of a terminal (plain text)."""
        return await self._call("read", target, "--lines", str(lines))

    @staticmethod
    def hc_tui_running():
        """Whether an hc-tui client runs on this machine (then Enter acts on its view)."""
        try:
            return subprocess.run(["pgrep", "-x", "-u", str(__import__("os").getuid()), "hc-tui"],
                                  capture_output=True, timeout=2).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    # ------------------------------------------------------------ which client shows the jump
    def app_running(self):
        """Whether a herdr app window answers on this machine (`herdr-app status`, cached for 5 s)."""
        t, ok = self._app_seen
        if time.monotonic() - t < 5:
            return ok
        try:
            ok = subprocess.run([*self.app_cmd, "status"], capture_output=True, timeout=3,
                                stdin=subprocess.DEVNULL).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        self._app_seen = (time.monotonic(), ok)
        return ok

    def client(self, popup=False):
        """Client Enter acts on: 'hc-tui', 'herdr-app' or 'attach'.

        hosts.toml `client` forces one. `auto`: hc-tui when it runs (or in popup mode), else the herdr app
        when its window runs, else attach in place.
        """
        if self.client_setting != "auto":
            return self.client_setting
        if popup or self.hc_tui_running():
            return "hc-tui"
        return "herdr-app" if self.app_running() else "attach"

    # ------------------------------------------------------------ herdr app (steered through its CLI)
    async def _app(self, *args):
        """Run `herdr-app do ...`; return its JSON answer (a dict, empty when it printed none)."""
        argv = [*self.app_cmd, "do", *args]
        p = None
        try:
            p = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL,
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            PROCS.add(p)
            out, err = await asyncio.wait_for(p.communicate(), 30)
        except (OSError, asyncio.TimeoutError) as e:
            _log(argv, None, str(e))
            raise BackendError(f"herdr-app {args[0]}: {e or 'timeout'}") from e
        finally:
            if p:
                PROCS.discard(p)
        text = out.decode(errors="replace")
        _log(argv, p.returncode, text + err.decode(errors="replace"))
        try:
            res = json.loads(text) if text.strip() else {}
        except ValueError:
            res = {}
        if p.returncode != 0 or (isinstance(res, dict) and res.get("error")):
            msg = res.get("error") if isinstance(res, dict) and res.get("error") else (err or out).decode(errors="replace")
            raise BackendError(f"herdr-app {args[0]}: {str(msg).strip()[:200] or f'exit {p.returncode}'}")
        return res if isinstance(res, dict) else {}

    async def app_hide_peek(self, address):
        """Close the herdr app peek showing terminal `address` (the resident hub hiding itself).

        `herdr-app status` lists the open overlays; the one naming the peek (or this terminal) is closed by
        its id. Without such an entry the top dialog is closed (`overlay.close` without id): a peek is a
        dialog and holds the keyboard while the hub is being typed into. Raises BackendError on failure.
        """
        argv = [*self.app_cmd, "status"]
        overlays = []
        try:
            p = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL,
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            PROCS.add(p)
            try:
                out, _ = await asyncio.wait_for(p.communicate(), 5)
            finally:
                PROCS.discard(p)
            overlays = json.loads(out.decode(errors="replace") or "{}").get("overlays") or []
            _log(argv, p.returncode, json.dumps(overlays))
        except (OSError, asyncio.TimeoutError, ValueError, AttributeError) as e:
            _log(argv, None, str(e))

        def ident(o):
            return o if isinstance(o, str) else (o.get("id") if isinstance(o, dict) else None)
        pick = next((ident(o) for o in overlays if ident(o) and ("peek" in str(ident(o))
                     or (address and address in json.dumps(o)))), None)
        await self._app("overlay.close", *(["--id", str(pick)] if pick else []))

    @staticmethod
    def _qualify(machine, ident):
        """Id as the app CLI spells it: remote ids carry a `machine/` prefix, local ones none."""
        ident = ident or ""
        return f"{machine}/{ident}" if machine and ident and "/" not in ident else ident

    @staticmethod
    def _unqualify(ident):
        """Id as the core labels it (without the app's `machine/` prefix)."""
        return (ident or "").rsplit("/", 1)[-1]

    async def app_focus(self, address):
        """Show terminal `address` in the herdr app: pane.focus, else agent.focus (a terminal without a pane)."""
        try:
            await self._app("pane.focus", "--terminal", address)
        except BackendError as e:
            try:
                await self._app("agent.focus", "--terminal", address)
            except BackendError:
                raise e from None

    async def app_space(self, machine, folder, prefer=None):
        """Id (as in the app's document, no machine prefix) of the app space for `folder` on `machine`.

        `prefer` (the raw space of the folder's live terminals) wins when the app has that space, then a
        space whose folder is `folder`; None when there is none.
        """
        async with self.conn() as c:
            r = await c.call("doc.get", {"name": "herdr-app", **({"on": machine} if machine else {})}, timeout=4)
        spaces = ((r or {}).get("value") or {}).get("spaces") or []
        ids = [x.get("id") for x in spaces]
        if prefer and prefer in ids:
            return prefer
        norm = folder.rstrip("/")
        return next((x["id"] for x in spaces if (x.get("folder") or "").rstrip("/") == norm), None)

    async def app_open_tab(self, machine, space, cwd, argv, name=""):
        """Run argv in a new, focused tab of app space `space` (`tab.new`); return the new terminal's address."""
        args = ["tab.new", "--space", self._qualify(machine, space), "--folder", cwd, "--argv", json.dumps(list(argv)),
                "--focus", "true"]
        res = await self._app(*args, *(["--name", name] if name else []))
        return self._answer_addr(machine, res)

    async def app_new_space(self, machine, cwd, argv, name=""):
        """Run argv in a new, focused space with one tab (`space.new`); return (address, space id)."""
        args = ["space.new", "--folder", cwd, "--argv", json.dumps(list(argv)), "--focus", "true"]
        if name:
            args += ["--name", name]
        if machine:
            args += ["--machine", machine]
        res = await self._app(*args)
        return self._answer_addr(machine, res), self._unqualify(str(res.get("space") or "")) or None

    def _answer_addr(self, machine, res):
        t = res.get("terminal")
        t = t.get("address") or t.get("id") if isinstance(t, dict) else t
        if not t:
            raise BackendError(f"herdr-app returned no terminal: {json.dumps(res)[:200]}")
        t = str(t)
        return f"{machine}/{t}" if machine and "/" not in t else t

    # ------------------------------------------------------------ document writes
    async def _update(self, c, apply):
        """rpc.rs `update`: doc.get, apply, doc.set with the read version; retry on conflict, 8 tries."""
        c.need("doc.get", "doc.set")
        for _ in range(self.TRIES):
            cur = await c.call("doc.get", {"name": "hc-tui"}) or {}
            doc = hcdoc.decode(cur.get("value"))
            _backup(cur.get("value"), cur.get("version", 0))
            apply(doc)
            if len(json.dumps(doc).encode()) > 1024 * 1024:
                raise BackendError("layout exceeds the core's document limit")
            try:
                return await c.call("doc.set", {"name": "hc-tui", "value": doc, "version": cur.get("version", 0)})
            except RpcError as e:
                if e.kind == "conflict":
                    continue
                raise BackendError(f"layout write failed: {e}; not replayed") from e
        raise BackendError("layout kept changing; retry")

    async def _request_focus(self, c, address):
        """Ask running hc-tui viewers to show `address` (hc-tui 0.1.52+ docs/layout.md "External focus
        requests"): they read `focus` from the layout only at start. Older hc-tui ignores this document."""
        if self.defer_focus:
            code = "import sys; from perchd.backend import _deferred_focus; _deferred_focus(sys.argv[1:])"
            subprocess.Popen([sys.executable, "-c", code, str(os.getpid()), address, *self.cmd],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            return
        for _ in range(self.TRIES):
            cur = await c.call("doc.get", {"name": "hc-tui-focus"}) or {}
            req = {"schema": 1, "id": f"perchd-{time.time_ns()}", "target": {"terminal": address}}
            try:
                return await c.call("doc.set", {"name": "hc-tui-focus", "value": req,
                                                "version": cur.get("version", 0)})
            except RpcError as e:
                if e.kind != "conflict":
                    raise BackendError(f"focus request failed: {e}") from e
        raise BackendError("focus request kept conflicting; retry")

    async def focus(self, address):
        """Make hc-tui show `address`: its space, its tab, the pane focused (edit.rs Change::Focus)."""
        async with self.conn() as c:
            terms = (await c.call("terminal.list", {}))["terminals"]
            t = next((x for x in terms if x["address"] == address), None)
            if not t:
                raise BackendError(f"{address} is gone")
            labels = t.get("labels") or {}
            if "herdr.space" not in labels:
                raise BackendError(f"{address} is not in an hc-tui space")
            machine = hcdoc.machine_of(address)
            tab_local = hcdoc.tab_of(t)
            members = [m["address"] for m in hcdoc.space_members(terms, machine, labels["herdr.space"])
                       if hcdoc.tab_of(m) == tab_local]
            fallback = hcdoc.balanced(members)
            inc = {x["address"]: x.get("created_ms") or 0 for x in terms}
            tab = hcdoc.layout_key(machine, tab_local)
            space = hcdoc.layout_key(machine, hcdoc.identity("space", labels["herdr.space"]))

            def apply(doc):
                try:
                    hcdoc.apply_focus(doc, tab, space, fallback, inc, address)
                except hcdoc.DocError as e:
                    raise BackendError(str(e)) from e
            await self._update(c, apply)
            await self._request_focus(c, address)
        _log(["focus", address], 0, f"tab {tab}")

    async def open_tab(self, machine, raw_space, cwd, argv):
        """Run argv in a new tab of an existing space, focused (creation.rs `creation_in`, new tab).

        Returns the new terminal's address.
        """
        async with self.conn() as c:
            terms = (await c.call("terminal.list", {}))["terminals"]
            members = hcdoc.space_members(terms, machine, raw_space)
            if not members:
                raise BackendError("the space has no terminals any more")
            space_local = hcdoc.identity("space", raw_space)
            raw_tab = hcdoc.opaque_id()
            tab_local = f"{space_local}/{hcdoc.identity('tab', raw_tab)}"
            order = hcdoc.tab_order(members)
            return await self._create(c, machine, cwd, argv, raw_space, raw_tab, space_local, tab_local, order, None)

    async def new_space(self, machine, cwd, argv, name=""):
        """Run argv in a new space with one tab, focused (creation.rs `workspace_creation_on_machine`).

        Returns (address, raw space id).
        """
        raw_space, raw_tab = hcdoc.opaque_id(), hcdoc.opaque_id()
        space_local = hcdoc.identity("space", raw_space)
        tab_local = f"{space_local}/{hcdoc.identity('tab', raw_tab)}"
        adoption = {"machine": machine, "space": raw_space,
                    "tabs": {hcdoc.layout_key(machine, tab_local): raw_tab}, "name": name, "custom_label": False}
        async with self.conn() as c:
            addr = await self._create(c, machine, cwd, argv, raw_space, raw_tab, space_local, tab_local, [], adoption)
        return addr, raw_space

    async def _create(self, c, machine, cwd, argv, raw_space, raw_tab, space_local, tab_local, order, adoption):
        """rpc.rs `Action::Create` for a NewTab: validate, terminal.run, then one CAS update."""
        c.need("doc.get", "doc.set", "terminal.run")
        space = hcdoc.layout_key(machine, space_local)
        tab = hcdoc.layout_key(machine, tab_local)
        cur = await c.call("doc.get", {"name": "hc-tui"}) or {}
        try:
            hcdoc.check_new_tab(hcdoc.decode(cur.get("value")), tab, space)
        except hcdoc.DocError as e:
            raise BackendError(str(e)) from e
        params = {"argv": list(argv), "cwd": cwd, "no_parent": True, "no_notify": True, "keep": True, "rm": True,
                  "env": {"HERDR_ENV": "1"},
                  "labels": {"herdr.space": raw_space, "herdr.tab": raw_tab, "herdr.seen": "0"}}
        if machine:
            params["on"] = machine
        try:
            res = await c.call("terminal.run", params, timeout=30)
        except BackendError as e:
            _log(["terminal.run", json.dumps(params)], None, str(e))
            raise BackendError(f"creation failed: {e}; not replayed") from e
        addr = res["address"]
        if machine and "/" not in addr:
            addr = f"{machine}/{addr}"
        _log(["terminal.run", json.dumps(params)], 0, addr)
        if adoption is not None and not adoption["name"]:
            adoption["name"] = hcdoc.suggested_name(res.get("cwd") or cwd) or "workspace"

        def apply(doc):
            try:
                t, s = hcdoc.apply_new_tab(doc, tab, space, addr)
                if adoption is not None:
                    doc.setdefault("adoptions", {}).setdefault(s, adoption)
                hcdoc.add_order(doc, s, order, t)
            except hcdoc.DocError as e:
                raise BackendError(str(e)) from e
        await self._update(c, apply)
        await self._request_focus(c, addr)
        return addr

    async def kill(self, address):
        """End the program in a terminal (terminal.kill)."""
        async with self.conn() as c:
            c.need("terminal.kill")
            try:
                await c.call("terminal.kill", {"terminal": address})
            except RpcError as e:  # a terminal run with rm=true is removed as it ends: that is success
                if "was removed" not in str(e):
                    raise
        _log(["kill", address], 0, "")

    # ------------------------------------------------------------ fallback without hc-tui
    async def open(self, machine, cwd, argv):
        """Start argv in a new terminal that outlives the hub; return its address (hc run)."""
        args = ["run", "--bg", "--json", "--no-parent", "--outlive-parent", "--cwd", cwd,
                *(["--on", machine] if machine else []), "--", *argv]
        out = await self._call(*args, timeout=30, log=True)
        try:
            addr = json.loads(out).get("address")
        except (ValueError, AttributeError):
            addr = None
        if not addr:
            m = re.search(r"\b((?:[\w.-]+/)?t[0-9a-z]+)\b", out)
            addr = m.group(1) if m else None
        if not addr:
            raise BackendError(f"hc run returned no address: {out.strip()[:200]}")
        if machine and "/" not in addr:
            addr = f"{machine}/{addr}"
        return addr

    def attach_argv(self, target):
        """Command that puts the current terminal on `target` (ctrl+\\ detaches)."""
        return [*self.cmd, "attach", target]

    def attach(self, target):
        """Attach in the foreground (the caller must have suspended its UI); return the exit code."""
        argv = self.attach_argv(target)
        print(f"\n  attaching to {target}  -  ctrl+\\ returns to the perchd hub\n", flush=True)
        try:
            rc = subprocess.run(argv).returncode
        except OSError as e:
            _log(argv, None, str(e))
            raise BackendError(f"hc attach: {e}") from e
        _log(argv, rc, "")
        return rc


def _deferred_focus(argv):
    """Child of a popup hub: wait until the hub (argv[0], a pid) exits and hc-tui closes the popup,
    then write the focus request for argv[1] with the hc command argv[2:]."""
    pid, address, cmd = int(argv[0]), argv[1], argv[2:]
    for _ in range(600):  # at most a minute
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    time.sleep(0.3)  # hc-tui closes the popup after its command exits

    async def go():
        b = HcBackend(" ".join(shlex.quote(x) for x in cmd))
        async with b.conn() as c:
            await b._request_focus(c, address)
    try:
        asyncio.run(go())
        _log(["focus-request", address], 0, "after the popup closed")
    except Exception as e:  # noqa: BLE001
        _log(["focus-request", address], None, str(e))
