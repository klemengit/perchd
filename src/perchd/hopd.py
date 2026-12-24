"""The resident process of `perchd hop` (see perchd.hop, the client side that starts it)."""

import asyncio
import datetime
import fcntl
import html
import json
import math
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import termios
import time
import tty

from perchd import folders, hcdoc  # hcdoc: the hc-tui layout document, as perchd writes it
from perchd import window as hub  # perchd's window hub socket (stdlib only)
from perchd.hop import PAD, RUN, SOCK, STATE, running

HOST = socket.gethostname()
POPUP_SIZE = (760, 480)  # logical pixels, as the jos-popup window rule
CONFIG = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "hop", "config.toml")
HOLD_DELAY = 0.0       # Alt held this long after a step shows the list (0 = at once)
HOLD_WATCHDOG = 3.0    # hide anyway this long after the last step (if no release came)
os.makedirs(STATE, exist_ok=True)
LOG = os.path.join(STATE, "hop.log")
KEYS = os.path.join(STATE, "keys.json")  # project folder -> the jump key it keeps
SEEN = os.path.join(STATE, "keys-seen.json")  # project folder -> the last day it was open
FORGET_DAYS = 30       # a saved key not open for this many days is given up
TABWAIT = 0.6          # after jumping to a space with tabs: the list stays this long for a tab number
POOL = "asdfgwertyuiozxvbnm"  # no h j k l q p c: those move, open, close, open perchd and show closed projects
SINGLES = len(POOL) - 4  # saved one-letter keys at most: the other letters start the two-letter keys
MAXW, MAXNAME = 60, 24  # widest list and longest name, in columns
# key help, drawn like the just-os popups (style.Help): key in plain text, what it does dimmed
FOOT = {"pick": [("key", "jump"), ("j/k", "move"), ("l", "open"), ("h", "close"), ("c", "closed"), ("p", "perchd")],
        "hold": [("release alt", "stay here")]}


def help_line(pairs):
    return "  ".join(f"\x1b[37m{k}\x1b[0m \x1b[90m{d}\x1b[0m" for k, d in pairs)


def log(*a):
    try:
        with open(LOG, "a") as f:
            f.write(time.strftime("%F %T ") + " ".join(str(x) for x in a) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- hc (herdr-core) over `hc connect`
class RpcError(Exception):
    def __init__(self, kind, msg):
        super().__init__(msg)
        self.kind = kind


class HC:
    """One `hc connect` session: JSON-RPC lines; lines without a known id are events."""

    def __init__(self, on_event):
        self.on_event, self.proc, self.n, self.pending = on_event, None, 0, {}

    async def open(self, subscribe=None):
        self.proc = await asyncio.create_subprocess_exec(
            "hc", "connect", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=1 << 24)
        self.reader = asyncio.create_task(self._read())
        await self.call("hello", {"generation": 1})
        if subscribe is not None:
            await self.call("events.subscribe", subscribe)

    async def _read(self):
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                break
            try:
                d = json.loads(line)
            except ValueError:
                continue
            fut = self.pending.pop(d.get("id"), None) if "id" in d else None
            if fut is None:
                self.on_event(d)
            elif not fut.done():
                fut.set_result(d)
        for fut in self.pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("hc connect closed"))
        self.pending.clear()

    @property
    def alive(self):
        return self.proc is not None and self.proc.returncode is None and not self.reader.done()

    async def call(self, method, params=None, timeout=8):
        self.n += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.n] = fut
        msg = {"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        await self.proc.stdin.drain()
        d = await asyncio.wait_for(fut, timeout)
        if "error" in d:
            e = d["error"]
            raise RpcError((e.get("data") or {}).get("kind"), f"{method}: {e.get('message')}")
        return d.get("result")

    def close(self):
        try:
            self.proc.kill()
        except (ProcessLookupError, AttributeError):
            pass


# ---------------------------------------------------------------- Hyprland sockets
class Hypr:
    def __init__(self):
        sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
        self.base = os.path.join(RUN, "hypr", sig)

    async def req(self, msg):
        r, w = await asyncio.open_unix_connection(os.path.join(self.base, ".socket.sock"))
        w.write(msg.encode())
        await w.drain()
        out = await r.read()
        w.close()
        return out.decode(errors="replace")

    async def j(self, what):
        try:
            return json.loads(await self.req("j/" + what))
        except ValueError:
            return {}

    async def dispatch(self, lua):
        out = await self.req("dispatch " + lua)
        if out.strip() != "ok":
            log("dispatch", lua, "->", out.strip()[:200])
        return out

    async def events(self, cb):
        while True:
            try:
                r, w = await asyncio.open_unix_connection(os.path.join(self.base, ".socket2.sock"), limit=1 << 22)
                while line := await r.readline():
                    name, _, data = line.decode(errors="replace").rstrip("\n").partition(">>")
                    try:
                        cb(name, data)
                    except Exception as e:  # noqa: BLE001  one bad event must not stop listening
                        log("event", name, type(e).__name__, e)
            except Exception as e:  # noqa: BLE001  e.g. an over-long line: reconnect
                log("socket2", type(e).__name__, e)
            await asyncio.sleep(1)


def setting(key, default):
    """One value from CONFIG; the default when the file or key is missing or broken."""
    import tomllib
    try:
        with open(CONFIG, "rb") as f:
            return tomllib.load(f).get(key, default)
    except (OSError, ValueError):
        return default


def lua_str(s):
    return json.dumps(s)


# ---------------------------------------------------------------- the list
# unseen: finished and you have not looked yet; done: finished and seen
GLYPH = {"waiting": "◐", "error": "✗", "working": "●", "unseen": "✓", "done": "✓", "idle": "·"}
RANK = {"waiting": 5, "error": 4, "working": 3, "unseen": 2, "done": 1, "idle": 0}
SGR = {"waiting": "33", "error": "31", "working": "32", "unseen": "1;32", "done": "90", "idle": "90"}
PANGO = {"waiting": "#e0af68", "error": "#f7768e", "working": "#9ece6a", "unseen": "#9ece6a", "done": None,
         "idle": None}
TITLE_JUNK = re.compile(r"^[^\w~./]+")


def machine_of(address):
    return address.split("/", 1)[0] if "/" in address else None


def term_state(t):
    st = t.get("status") or {}
    s = st.get("state") if isinstance(st, dict) else st
    msg = (st.get("msg") or "") if isinstance(st, dict) else ""
    if (t.get("labels") or {}).get("just-doc") == "waiting" and "still running" in msg:
        return "waiting"
    if s in ("done", "idle") and (t.get("turn") or 0) > seen_turn(t):  # hc-tui's unseen rule
        return "unseen"
    return {"blocked": "waiting", "waiting": "waiting", "error": "error", "working": "working",
            "done": "done"}.get(s, "idle")


def seen_turn(t):
    """The last turn you looked at: hc-tui writes it to the herdr.seen label (missing or broken = 0)."""
    try:
        return int((t.get("labels") or {}).get("herdr.seen") or 0)
    except ValueError:
        return 0


def term_cwd(t):
    labels = t.get("labels") or {}
    fg = t.get("foreground") or {}
    return labels.get("claude.cwd") or fg.get("cwd") or t.get("cwd") or ""


def suggested_name(cwd):
    home = os.path.expanduser("~")
    if cwd.rstrip("/") == home:
        return "~"
    return cwd.rstrip("/").rsplit("/", 1)[-1] or "workspace"


def clean_title(s):
    s = TITLE_JUNK.sub("", (s or "").strip())
    return "" if s in ("Claude Code", "bash", "zsh", "fish") else s


def clip(s, n):
    return s if len(s) <= n else s[:max(n - 1, 0)] + "…" if n else ""


def identity(kind, raw):
    return f"{kind}:{len(raw)}:{raw}"


def layout_key(machine, local):
    m = machine or ""
    return f"{len(m)}:{m}/{local}"


def tab_local_of(t):
    labels = t.get("labels") or {}
    tab = labels.get("herdr.tab")
    return identity("space", labels["herdr.space"]) + "/" + (identity("tab", tab) if tab is not None else "tab:!default")


def build(terms, doc):
    """Spaces grouped by machine (local first), in creation order; returns (spaces, flat items)."""
    adoptions = doc.get("adoptions") or {}
    doc_tabs = doc.get("tabs") or {}
    spaces = {}
    for t in terms:
        labels = t.get("labels") or {}
        if t.get("state") == "finished" or "herdr.space" not in labels:
            continue
        m = machine_of(t["address"])
        raw = labels["herdr.space"]
        skey = layout_key(m, identity("space", raw))
        sp = spaces.setdefault(skey, {"key": skey, "machine": m, "raw": raw, "created": t.get("created_ms") or 0,
                                      "tabs": {}, "cwd": term_cwd(t)})
        sp["created"] = min(sp["created"], t.get("created_ms") or 0)
        sp["tabs"].setdefault(tab_local_of(t), []).append(t)
    out = []
    # local first, then the other machines by name: the order hc-tui's Alt+Up/Down steps through
    for sp in sorted(spaces.values(), key=lambda s: (s["machine"] is not None, s["machine"] or "", s["created"])):
        a = adoptions.get(sp["key"]) or {}
        # hc-tui names a space after its terminal's folder now, unless you renamed it
        # (the adoption's saved name goes stale when the session moves folders).
        sp["name"] = (a.get("custom_label") and a.get("name")) or suggested_name(sp["cwd"])
        sp["label"] = sp["name"]  # in the list the machine has its own header line
        if sp["machine"]:
            sp["name"] += f" @{sp['machine']}"
        order = (doc.get("order") or {}).get(sp["key"]) or []
        tabs = []
        for tl, members in sp["tabs"].items():
            tkey = layout_key(sp["machine"], tl)
            entry = doc_tabs.get(tkey) or {}
            members.sort(key=lambda x: x.get("created_ms") or 0)
            state = max((term_state(x) for x in members), key=RANK.get)
            focused = entry.get("focused")
            lead = next((x for x in members if x["address"] == focused), None) or \
                next((x for x in members if term_state(x) == state), members[0])
            st = lead.get("status") or {}
            msg = st.get("msg") if isinstance(st, dict) else ""
            nice = entry.get("name") or clean_title(lead.get("title"))
            title = nice or (lead.get("foreground") or {}).get("name") or "shell"
            if state in ("waiting", "error", "working"):  # what it does or asks
                msg = " ".join((msg or {"waiting": "needs you", "error": "failed"}.get(state, "")).split())
            else:  # unseen, done and idle: the session's title
                msg = nice
            tabs.append({"key": tkey, "local": tl, "space": sp["key"], "state": state, "title": title, "nice": nice,
                         "msg": msg, "since": lead.get("status_ms") or 0, "term": lead["address"], "members": [x["address"] for x in members],
                         "created": members[0].get("created_ms") or 0,
                         "pos": order.index(tl) if tl in order else 10_000})
        tabs.sort(key=lambda x: (x["pos"], x["created"]))
        sp["tablist"] = tabs
        out.append(sp)
    items = []  # one per space: its state and text come from the most urgent tab
    for sp in out:
        tabs = sp["tablist"]
        urgent = max(tabs, key=lambda t: RANK[t["state"]])
        last = (doc.get("active") or {}).get(sp["key"])
        items.append({"key": sp["key"], "name": sp["name"], "label": sp["label"], "machine": sp["machine"],
                      "path": sp["cwd"],
                      "state": urgent["state"], "desc": urgent["msg"], "since": urgent["since"], "tabs": tabs,
                      "active": next((n for n, t in enumerate(tabs) if t["key"] == last), 0),
                      "members": [a for t in tabs for a in t["members"]]})
    return out, items


def age(ms):
    """How long ago a state changed: now, 5m, 3h, 2d ('' when unknown)."""
    if not ms:
        return ""
    s = max(time.time() - ms / 1000, 0)
    return "now" if s < 60 else f"{int(s // 60)}m" if s < 3600 else f"{int(s // 3600)}h" if s < 86400 else f"{int(s // 86400)}d"


AGEW = 6  # the right column: two spaces and "here", "now", "59m", "23h", "12d"


def tab_strip(it, room):
    """`1● 2◐ 3·` for a space with tabs, cut with `…` to `room` columns: (coloured, plain)."""
    tabs = it["tabs"]
    if len(tabs) < 2:
        return "", ""
    cells = [f"{n}{GLYPH[t['state']]}" for n, t in enumerate(tabs, 1)]
    shown = len(cells)
    if len(" ".join(cells)) > room:
        while shown and len(" ".join(cells[:shown]) + " …") > room:
            shown -= 1
    colour = []
    for n, t in enumerate(tabs[:shown]):
        num = "\x1b[1;4;97m" if n == it["active"] else "\x1b[37m"
        colour.append(f"{num}{n + 1}\x1b[22;24;39m\x1b[{'37' if t['state'] == 'idle' else SGR[t['state']]}m{GLYPH[t['state']]}\x1b[22;39m")
    plain = cells[:shown]
    if shown < len(cells) and room > 0:
        colour.append("\x1b[90m…\x1b[39m")
        plain.append("…")
    return " ".join(colour), " ".join(plain)


def words_of(name):
    return [w for w in re.split(r"[-_ .]+", name.lower()) if w]


def codes_of(items):
    """Per item, the letters its key is preferably made of, in order.

    That is the name read from the word that tells it apart: leading words shared with a neighbour on the
    same machine are left out, and so are words that start with a reserved key (h j k l q p c).
    """
    words = [words_of(it["label"]) for it in items]
    codes, nameless = [], 0
    for i, (it, w) in enumerate(zip(items, words)):
        near = [words[j] for j, o in enumerate(items) if j != i and o["machine"] == it["machine"]]
        k = 0
        while k < len(w) - 1 and any(o[:k + 1] == w[:k + 1] for o in near):
            k += 1
        rest = w[k:]
        rest = [x for x in rest if x[0] in POOL] or rest  # "home" in home-server starts with a reserved key
        letters = "".join(rest)
        code = "".join(dict.fromkeys(c for c in letters if c in POOL))
        if not code:  # "~", "123": take the letters in POOL order, each such name starting one later
            code = POOL[nameless % len(POOL):] + POOL[:nameless % len(POOL)]
            nameless += 1
        codes.append(code)
    return codes


def candidates(code):
    """Keys to try for a name with letters `code`, best first: its own letters, then any."""
    yield from code
    for a in code:
        yield from (a + b for b in code + POOL if b != a)
    yield from POOL
    yield from (a + b for a in POOL for b in POOL)


def clashes(key, taken):
    """One of the two keys is the start of the other, so both cannot be typed."""
    return any(t.startswith(key) or key.startswith(t) for t in taken)


def project_of(it):
    """What a saved key belongs to: the folder (the real one for a symlink here), on whichever machine."""
    path = it.get("path")
    if not path:
        return "label:" + it["label"]
    return path.rstrip("/") or "/" if it["machine"] else os.path.realpath(path)


def load_keys():
    """{project: key} from KEYS; entries that cannot be typed or clash with an earlier one are dropped."""
    try:
        with open(KEYS) as f:
            data = dict(json.load(f))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError) as e:
        log("keys", type(e).__name__, e)
        return {}
    saved = {}
    for project, key in data.items():
        if isinstance(key, str) and key and set(key) <= set(POOL) and not clashes(key, saved.values()):
            saved[project] = key
    return saved


def load_seen():
    """{project: "YYYY-MM-DD"} from SEEN, or {}."""
    try:
        with open(SEEN) as f:
            return {k: v for k, v in dict(json.load(f)).items() if isinstance(v, str)}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError) as e:
        log("seen", type(e).__name__, e)
        return {}


def forget_keys(saved, seen, live, today):
    """Note today for the `live` projects; drop saved keys not open for FORGET_DAYS days.

    A saved key without a day yet counts as seen today. Returns True when `saved` or `seen` changed.
    """
    changed = False
    for project in set(live) | (set(saved) - set(seen)):
        if seen.get(project) != today:
            seen[project], changed = today, True
    cut = (datetime.date.fromisoformat(today) - datetime.timedelta(days=FORGET_DAYS)).isoformat()
    for project in [p for p in saved if p not in live and seen.get(p, today) < cut]:
        del saved[project]
        seen.pop(project, None)
        changed = True
    return changed


def save_json(path, data):
    try:
        with open(path + ".tmp", "w") as f:
            json.dump(data, f, indent=1)
        os.replace(path + ".tmp", path)
    except OSError as e:
        log("save", path, type(e).__name__, e)


def save_keys(saved):
    try:
        with open(KEYS + ".tmp", "w") as f:
            json.dump(saved, f, indent=1)
        os.replace(KEYS + ".tmp", KEYS)
    except OSError as e:
        log("keys", type(e).__name__, e)


def assign_keys(items, saved, live=None):
    """Give every item a `jump` (the key to type; `key` is the layout key).

    `saved`: {project: key}, lower case and prefix-free; rows on other machines show it in capitals.
    Without `live` the items are the live rows, and a project seen for the first time is added to
    `saved` for good. With `live` (the live rows' keys) they are closed rows and nothing is added.
    A row without a saved key to show (a closed project never open, a second row of the same folder)
    gets a two-letter key for now that clashes with no saved and no shown key.
    Returns True when `saved` got new keys.
    """
    cased = lambda key, it: key.upper() if it["machine"] else key
    rows = [(it, project_of(it), code) for it, code in zip(items, codes_of(items))]
    added = False
    if live is None:
        for _, project, code in rows:
            if project in saved:
                continue
            full = sum(len(k) == 1 for k in saved.values()) >= SINGLES
            key = next((k for k in candidates(code)
                        if not (full and len(k) == 1) and not clashes(k, saved.values())), None)
            if key:
                saved[project], added = key, True
    shown, rest = set(live or ()), []
    for it, project, code in rows:
        key = cased(saved.get(project, ""), it)
        if key and key not in shown:
            it["jump"] = key
            shown.add(key)
        else:
            rest.append((it, code))
    used = shown | set(saved.values()) | {k.upper() for k in saved.values()}
    for it, code in rest:
        it["jump"] = next((cased(k, it) for k in candidates(code)
                           if len(k) == 2 and not clashes(cased(k, it), used)), "")
        if it["jump"]:
            used.add(it["jump"])
    return added


def live_cwds(terms):
    """(machine, cwd) of every terminal in the list: what makes a project folder live."""
    return [(machine_of(t["address"]), term_cwd(t)) for t in terms
            if t.get("state") != "finished" and "herdr.space" in (t.get("labels") or {})]


def closed_items(cache, mem, terms, live_items, saved):
    """hop's closed section: the hub's project folders without a live terminal, each with a `jump`
    that does not clash with the live rows' keys. None when perchd wrote no data yet."""
    if cache is None:
        return None
    rows = folders.closed_rows(cache, mem, live_cwds(terms))
    for r in rows:
        r["since"] = folders.ts(r["seen"]) * 1000
    assign_keys(rows, saved, live=[it["jump"] for it in live_items])
    return rows


# ---------------------------------------------------------------- the resident process
class Hop:
    def __init__(self):
        self.hc = None
        self.dirty = False
        self.hypr = Hypr()
        self.terms, self.doc = [], {}
        self.spaces, self.items = [], []
        self.keys = load_keys()   # project -> saved jump key
        self.seen = load_seen()   # project -> last day it was open
        self.mode = None          # None, "arming", "hold", "pick"
        self.held = False
        self.last_step = 0.0
        self.cursor = 0
        self.tasks = set()  # running background tasks, see spawn()
        self.prev_space = None  # layout key of the space shown before the current one
        self.typed = ""           # letters of a key typed so far while picking
        self.waiting_tab = None   # layout key of the space waiting for a tab number
        self.tab_timer = None
        self.focusing = asyncio.Lock()  # a tab number can follow before the space jump is written
        self.me = None            # address of our own foot window
        self.hct = None           # address of the hc-tui window
        self.hct_title = ""
        self.prev = None          # window focused before pick
        self.bars = set()
        self.last_bar = None
        self.refresh_task = None
        self.want = (60, 18)      # columns and rows the list needs
        self.fitted = None        # window size last asked of Hyprland
        self.tty = sys.stdout.isatty()
        self.had_focus = False
        self.show_closed = False  # c: the closed projects section is shown
        self.perchd = None        # (tui_cache.json, hub.json) read when c was pressed
        self.closed = []          # rows of the closed section; None: no perchd data yet

    # ---------- hc
    def on_hc_event(self, d):
        if self.refresh_task is None or self.refresh_task.done():
            self.refresh_task = asyncio.create_task(self.refresh(delay=0.04))
        else:
            self.dirty = True

    async def hc_keepalive(self):
        """Three `hc connect` sessions: calls, terminal events, hc-tui document events.
        A subscribed session only streams events, so calls need their own."""
        conns = []
        while True:
            try:
                if not conns or not all(c.alive for c in conns):
                    for c in conns:
                        c.close()
                    self.hc = HC(self.on_hc_event)
                    await self.hc.open()
                    terms = HC(self.on_hc_event)
                    await terms.open(subscribe={})
                    docs = HC(self.on_hc_event)
                    await docs.open(subscribe={"docs": ["hc-tui"]})
                    conns = [self.hc, terms, docs]
                    await self.refresh()
            except Exception as e:  # noqa: BLE001 - keep the resident process alive
                log("hc", type(e).__name__, e)
            await asyncio.sleep(2)

    async def refresh(self, delay=0):
        if delay:
            await asyncio.sleep(delay)
        self.dirty = False
        try:
            self.terms = (await self.hc.call("terminal.list", {}))["terminals"]
            self.doc = (await self.hc.call("doc.get", {"name": "hc-tui"}) or {}).get("value") or {}
        except Exception as e:  # noqa: BLE001
            log("refresh", type(e).__name__, e)
            return
        self.spaces, self.items = build(self.terms, self.doc)
        if forget_keys(self.keys, self.seen, {project_of(it) for it in self.items},
                       datetime.date.today().isoformat()):
            save_keys(self.keys)
            save_json(SEEN, self.seen)
        if assign_keys(self.items, self.keys):
            save_keys(self.keys)
        if self.show_closed:
            self.derive_closed()
        rows = self.listed()
        if not any(it["jump"].startswith(self.typed) for it in rows):
            self.typed = ""
        self.cursor = min(self.cursor, max(len(rows) - 1, 0))
        self.draw()
        self.push_bar()
        if self.dirty:  # something changed while we were reading
            self.refresh_task = asyncio.create_task(self.refresh(delay=0.04))

    # ---------- closed projects (c)
    def listed(self):
        """The rows that keys and the cursor move over: the live ones, then the closed section when shown."""
        return self.items + (self.closed or []) if self.show_closed else self.items

    def derive_closed(self):
        cache, mem = self.perchd or (None, {})
        self.closed = closed_items(cache, mem, self.terms, self.items, self.keys)

    def toggle_closed(self):
        self.show_closed = not self.show_closed
        self.typed = ""
        if self.show_closed:
            self.perchd = folders.read_state()
            self.derive_closed()
        else:
            self.closed = []
            self.cursor = min(self.cursor, max(len(self.items) - 1, 0))
        self.draw()

    async def open_closed(self, row):
        """Hide the list and ask the perchd window hub to open the project, as Enter on its row there would.
        Without a running hub, start one (parked) and retry for about 3 s."""
        await self.hide()
        cmd = f"open {row['host']} {row['path']}"

        def go():
            out = hub.poke(cmd)
            if out is None:
                hub.client("start")
                end = time.monotonic() + 3
                while out is None and time.monotonic() < end:
                    time.sleep(0.2)
                    out = hub.poke(cmd)
            return out
        out = await asyncio.to_thread(go)
        if out != "ok":
            log("open", cmd, "->", out or "no perchd window hub")
            notify(f"hop: could not open {row['name']}: {out or 'perchd did not start'}")

    # ---------- where you are
    def current_index(self):
        """The space hc-tui shows. Its window title, "{hostname}: {workspace}", names it by its label
        (no "@machine"); between twins on two machines the focused terminal decides, else the title's
        hostname (the machine's OS name: ours or blank for here), else the twin nearest the focused one,
        since the layout's focus can lag one Alt+Up/Down step behind the title."""
        host, sep, name = self.hct_title.partition(": ")
        focus = self.doc.get("focus")
        by_focus = next((i for i, it in enumerate(self.items) if focus in it["members"]), None)
        if not sep:
            return by_focus
        same = [i for i, it in enumerate(self.items) if it["label"] == name]
        if not same or by_focus in same:
            return by_focus
        if len(same) > 1 and host:
            here = [i for i in same if (self.items[i]["machine"] is None) == (host == HOST)]
            same = here or same
        if len(same) > 1 and by_focus is not None:
            n = len(self.items)
            return min(same, key=lambda i: min((i - by_focus) % n, (by_focus - i) % n))
        return same[0]

    # ---------- drawing (our own tty, inside the foot window)
    def draw(self):
        if not self.tty:
            return
        cur = self.current_index()
        sel = self.cursor if self.mode == "pick" else cur
        shown = self.listed()
        namew = min(MAXNAME, max([len(it["label"]) for it in shown] + [8]))
        keyw = max([len(it["jump"]) for it in shown] + [1])
        # a row is: mark, space, key, space, glyph, space, name, [2 spaces, tabs], [2 spaces, description], margin
        try:
            maxw = os.get_terminal_size().columns - 4  # fixed popup: 2 columns margin each side, like style.Box
        except OSError:
            maxw = MAXW
        room = maxw - namew - keyw - 8 - AGEW
        longest = max([len(it["desc"]) for it in self.items] + [0])
        keep = min(longest, 12) + 2 if longest else 0  # tabs never squeeze the text to nothing
        tabw = max([len(tab_strip(it, room - 2 - keep)[1]) for it in self.items] + [0])
        tabcol = tabw + 2 if tabw else 0
        descw = max(min(room - tabcol, longest), 0)
        width = maxw  # the popup has a fixed size: long names and tabs squeeze the description, never overflow
        namew = max(min(namew, width - keyw - 8 - tabcol - AGEW), 8)
        descw = max(width - namew - keyw - 8 - tabcol - AGEW, 0)
        lines = []
        sel_line = 0
        last_machine = None
        for i, it in enumerate(self.items):
            if it["machine"] != last_machine:
                head = f"   {it['machine']} "
                lines.append(f"\x1b[90m{head}{'─' * (width - len(head) - 1)}\x1b[0m")
            last_machine = it["machine"]
            g = f"\x1b[{SGR[it['state']]}m{GLYPH[it['state']]}\x1b[0m"
            mark = "\x1b[1;94m▌\x1b[0m" if i == cur else " "
            # the space you are on says so; others say how long ago their state changed
            when = "\x1b[1;94m  here\x1b[0m" if i == cur else f"\x1b[90m{age(it['since']):>{AGEW}}\x1b[0m"
            name = clip(it["label"], namew).ljust(namew)
            strip, plain = tab_strip(it, tabw)
            fill = " " * (tabw - len(plain))
            tabs = f"  {strip}{fill}" if tabw else ""
            desc = clip(it["desc"], descw).ljust(descw)
            jump, pad = it["jump"], " " * (keyw - len(it["jump"]))
            key = f"\x1b[1;33m{jump}"
            if self.typed and jump.startswith(self.typed):  # typed letters faint, the next one bright
                key = f"\x1b[2;33m{self.typed}\x1b[22;1m{jump[len(self.typed):]}"
            body = f" {key}\x1b[0m{pad} {g} \x1b[1m{name}\x1b[22m{tabs}  \x1b[90m{desc}\x1b[0m"
            if i == sel:
                body = (f"\x1b[48;5;237m {key}\x1b[22;39m{pad} {g}\x1b[48;5;237m \x1b[1;97m{name}\x1b[22;39m"
                        f"{tabs}  \x1b[37m{desc}\x1b[39m")
            if not jump.startswith(self.typed):  # cannot be reached with what is typed: all grey
                bg = "\x1b[48;5;237m" if i == sel else ""
                tabs = f"  {plain}{fill}" if tabw else ""
                body = f"{bg}\x1b[2;90m {jump}{pad} {GLYPH[it['state']]} {name}{tabs}  {desc}"
            lines.append(f"{mark}{body}\x1b[0m{when}")
            if i == sel:
                sel_line = len(lines) - 1
        if not self.items:
            lines.append("\x1b[90m   no hc-tui sessions\x1b[0m")
        if self.show_closed:
            last_machine = False
            for i, it in enumerate(self.closed or [], len(self.items)):
                if it["machine"] != last_machine:
                    head = "   closed " + (f"@{it['machine']} " if it["machine"] else "")
                    lines.append(f"\x1b[90m{head}{'─' * (width - len(head) - 1)}\x1b[0m")
                last_machine = it["machine"]
                name = clip(it["label"], namew).ljust(namew)
                jump = it["jump"]
                pad = " " * (keyw - len(jump))
                when = f"\x1b[90m{age(it['since']):>{AGEW}}\x1b[0m"
                gap = " " * (width - namew - keyw - 6 - AGEW)  # the tabs and description columns, empty
                if not jump.startswith(self.typed):
                    body = f"\x1b[2;90m {jump}{pad}   {name}{gap}"
                elif self.typed:
                    body = f" \x1b[2;33m{self.typed}\x1b[22;1m{jump[len(self.typed):]}\x1b[0m{pad}   \x1b[90m{name}{gap}"
                else:
                    body = f" \x1b[1;33m{jump}\x1b[0m{pad}   \x1b[90m{name}{gap}"
                if i == sel:
                    body = "\x1b[48;5;237m" + body.replace("\x1b[0m", "\x1b[0;48;5;237m").replace("\x1b[90m", "\x1b[37m")
                    sel_line = len(lines)
                lines.append(f" {body}\x1b[0m{when}")
            if self.closed is None:
                lines.append("\x1b[90m   no perchd data yet\x1b[0m")
            elif not self.closed:
                lines.append("\x1b[90m   no closed projects\x1b[0m")
        foot = FOOT["pick" if self.mode == "pick" else "hold"]
        waiting = next((it for it in self.items if it["key"] == self.waiting_tab), None)
        if waiting:
            foot = None
        foot = help_line(foot) if isinstance(foot, list) else f"\x1b[37m1-{min(len(waiting['tabs']), 9)}\x1b[0m \x1b[90mswitches tab\x1b[0m"
        self.want = (width, len(lines) + 3)
        try:
            rows = os.get_terminal_size().lines
        except OSError:
            rows = len(lines) + 3
        room = max(rows - 3, 1)  # a blank line on top, one above the key help, the key help
        if len(lines) > room:  # the fixed-size popup shows the part around the selected row
            top = min(max(sel_line - room // 2, 0), len(lines) - room)
            lines = lines[top:top + room]
        # like the just-os popups: one blank line on top, 2 columns in, key help on the last line but one
        body = [""] + [" " + l for l in lines]
        body += [""] * max(rows - 2 - len(body), 1) + ["  " + foot]
        # no autowrap: the window may still have its old size for a moment
        sys.stdout.write("\x1b[?25l\x1b[?7l\x1b[H\x1b[2J" + "\r\n".join(body))
        sys.stdout.flush()
        if self.mode in ("hold", "pick"):
            self.spawn(self.fit())

    async def fit(self):
        """Size our window to the list and centre it."""
        if not (self.tty and self.me):
            return
        rows, cols, xpx, ypx = struct.unpack("HHHH", fcntl.ioctl(1, termios.TIOCGWINSZ, bytes(8)))
        if not (rows and cols and xpx and ypx):
            return
        mons = await self.hypr.j("monitors") or []
        scale = next((m["scale"] for m in mons if m.get("focused")), 1)
        pad = 2 * round(PAD * scale)
        w, h = POPUP_SIZE  # the same size as just-os popups (agents, power, jos top)
        if (w, h) == self.fitted and (cols, rows) == self.want:
            return
        self.fitted = (w, h)
        win = lua_str("address:" + self.me)
        await self.hypr.dispatch(f"hl.dsp.window.resize({{ x = {w}, y = {h}, window = {win} }})")
        await self.hypr.dispatch(f"hl.dsp.window.center({{ window = {win} }})")

    # ---------- waybar
    def bar_line(self):
        cur = self.current_index()
        cur_space = self.items[cur]["key"] if cur is not None else None
        parts, tips = [], []
        for sp in self.spaces:
            glyphs = ""
            for t in sp["tablist"]:
                g = html.escape(GLYPH[t["state"]])
                c = PANGO[t["state"]]
                glyphs += f'<span color="{c}">{g}</span>' if c else f'<span alpha="45%">{g}</span>'
            name = html.escape(sp["name"])
            if sp["key"] == cur_space:
                name = f"<b><u>{name}</u></b>"
            parts.append(f"{name} {glyphs}")
        keyw = max([len(it["jump"]) for it in self.items] + [1])
        for it in self.items:
            tips.append(f"{it['jump']:<{keyw}}  {GLYPH[it['state']]} {it['name']}")
        states = {it["state"] for it in self.items}
        cls = next((s for s in ("waiting", "error", "unseen") if s in states), "")
        return json.dumps({"text": "  ".join(parts), "tooltip": html.escape("\n".join(tips)) or "no sessions",
                           "class": cls}) + "\n"

    def push_bar(self):
        line = self.bar_line()
        if line == self.last_bar:
            return
        self.last_bar = line
        for w in list(self.bars):
            try:
                w.write(line.encode())
            except Exception:  # noqa: BLE001
                self.bars.discard(w)

    # ---------- window handling
    async def find_me(self):
        ppid = os.getppid()
        for _ in range(100):
            for c in await self.hypr.j("clients") or []:
                if c.get("pid") == ppid or (c.get("class") == "hop" and c.get("title") == "hop"):
                    self.me = c["address"]
                    return
            await asyncio.sleep(0.05)
        log("own window not found")

    def is_hctui(self, w):
        if not w or not w.get("address"):
            return False
        if (w.get("title") or "").startswith(HOST + ": "):
            return True
        return has_child(w.get("pid"), "hc-tui")

    async def show(self, focus):
        if not self.me:
            await self.find_me()
        ws = await self.hypr.j("activeworkspace")
        target = ws.get("name") or str(ws.get("id", 1))
        await self.hypr.dispatch(f"hl.dsp.window.move({{ workspace = {lua_str(target)}, follow = false, window = {lua_str('address:' + self.me)} }})")
        self.fitted = None
        await self.fit()  # again here: centring needs the workspace it is shown on
        if focus:
            await self.hypr.dispatch(f"hl.dsp.focus({{ window = {lua_str('address:' + self.me)} }})")
        else:
            w = await self.hypr.j("activewindow")
            if w.get("address") == self.me and self.hct:
                await self.hypr.dispatch(f"hl.dsp.focus({{ window = {lua_str('address:' + self.hct)} }})")

    async def hide(self):
        self.mode = None
        self.typed = ""
        self.show_closed, self.closed = False, []
        self.stop_waiting()
        self.draw()
        if self.me:
            await self.hypr.dispatch(f"hl.dsp.window.move({{ workspace = \"special:hop\", follow = false, window = {lua_str('address:' + self.me)} }})")

    def spawn(self, coro):
        """create_task that keeps a reference: asyncio holds tasks only weakly, so an unreferenced
        listener can be garbage-collected mid-wait and silently stop (no events, no log)."""
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.task_done)
        return t

    def task_done(self, t):
        """Drop a finished task; log its error, which asyncio would otherwise drop without a word."""
        self.tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            e = t.exception()
            log("task", t.get_coro().__name__, type(e).__name__, e)

    def on_hypr_event(self, name, data):
        if name == "windowtitlev2":
            addr, _, title = data.partition(",")
            addr = "0x" + addr if not addr.startswith("0x") else addr
            if addr == self.hct or (title.startswith(HOST + ": ") and self.hct is None):
                before = self.current_index()
                self.hct, self.hct_title = addr, title
                after = self.current_index()
                if before is not None and before != after:
                    self.prev_space = self.items[before]["key"]  # Alt+Space starts here
                self.draw()
                self.push_bar()
        elif name == "activewindowv2":
            addr = data if data.startswith("0x") else "0x" + data
            if addr == self.me:
                self.had_focus = True
            elif self.mode == "pick" and self.me and addr != "0x" and self.had_focus:
                # you went elsewhere; focus events from before our window got focus don't count
                self.spawn(self.hide())

    # ---------- commands
    async def step(self):
        self.last_step = time.monotonic()
        if self.mode == "pick":
            return
        w = await self.hypr.j("activewindow")
        if not self.is_hctui(w):
            return
        self.hct, self.hct_title = w["address"], w.get("title") or self.hct_title
        self.held = True
        if self.mode is None:
            self.mode = "arming"
            self.spawn(self.arm())

    async def arm(self):
        await asyncio.sleep(HOLD_DELAY)
        if self.mode != "arming" or not self.held:
            if self.mode == "arming":
                self.mode = None
            return
        self.mode = "hold"
        self.draw()
        await self.show(focus=False)
        while self.mode == "hold":
            await asyncio.sleep(0.25)
            if time.monotonic() - self.last_step > HOLD_WATCHDOG:
                log("hold watchdog: no Alt release seen")
                await self.hide()

    async def release(self):
        self.held = False
        if self.mode in ("arming", "hold"):
            await self.hide()

    async def on_screen(self):
        """Is our window on a normal workspace (not parked in special:hop)?"""
        for c in await self.hypr.j("clients") or []:
            if c.get("address") == self.me:
                return not (c.get("workspace") or {}).get("name", "").startswith("special:")
        return False

    async def pick(self):
        if self.waiting_tab is not None:  # already jumped: just close
            await self.leave()
            return
        if self.mode == "pick" and not await self.on_screen():
            log("pick: list was marked open but is hidden; opening it")
            self.mode = None
        if self.mode == "pick":
            await self.hide()
            if self.prev:
                await self.hypr.dispatch(f"hl.dsp.focus({{ window = {lua_str('address:' + self.prev)} }})")
            return
        w = await self.hypr.j("activewindow")
        self.prev = w.get("address")
        if self.is_hctui(w):
            self.hct, self.hct_title = w["address"], w.get("title") or self.hct_title
        elif self.hct is None:
            for c in await self.hypr.j("clients") or []:
                if self.is_hctui(c):
                    self.hct, self.hct_title = c["address"], c.get("title") or ""
        cur = self.current_index()
        start = setting("start", "current")
        if start == "waiting":
            first = next((i for i, it in enumerate(self.items) if it["state"] == "waiting" and i != cur), None)
        elif start == "previous":  # Enter swaps back to the previous space
            first = next((i for i, it in enumerate(self.items) if it["key"] == self.prev_space and i != cur), None)
        else:  # "current": the cursor starts on the space you are on
            first = None
        self.cursor = first if first is not None else (cur or 0)
        self.mode = "pick"
        self.had_focus = False
        self.typed = ""
        self.draw()
        await self.show(focus=True)

    async def choose(self, i, tab=None, stay=False):
        """Go to space `i`: onto tab `tab` (0-based), else the one it had active.
        With `stay` the list stays up and focused, for a tab number; leave() ends that."""
        if i >= len(self.items):  # a closed project
            rows = self.listed()
            if i < len(rows):
                await self.open_closed(rows[i])
            return
        if not (0 <= i < len(self.items)):
            return
        it = self.items[i]
        term = it["tabs"][it["active"] if tab is None else tab]["term"]
        if not stay:
            await self.hide()
        async with self.focusing:
            try:
                await self.focus_term(term)
            except Exception as e:  # noqa: BLE001
                log("focus", term, type(e).__name__, e)
                notify(f"hop: could not switch to {it['name']}: {e}")
        if not stay:
            await self.focus_hctui()

    async def focus_hctui(self):
        if self.hct:
            await self.hypr.dispatch(f"hl.dsp.focus({{ window = {lua_str('address:' + self.hct)} }})")
        else:
            launch_hctui()

    async def open_perchd(self):
        """Hide the list and show the perchd hub (its own resident window)."""
        await self.hide()
        try:
            subprocess.Popen([os.path.expanduser("~/.local/bin/perchd"), "show"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            log("perchd", e)
            notify(f"hop: could not start perchd: {e}")

    async def leave(self):
        """Hide the list after a jump and give hc-tui the focus."""
        await self.hide()
        await self.focus_hctui()

    async def focus_term(self, address):
        """Make hc-tui show `address` (perchd's backend.focus, over the open connection)."""
        t = next(x for x in self.terms if x["address"] == address)
        labels = t.get("labels") or {}
        machine = hcdoc.machine_of(address)
        tab_local = hcdoc.tab_of(t)
        members = [m["address"] for m in hcdoc.space_members(self.terms, machine, labels["herdr.space"])
                   if hcdoc.tab_of(m) == tab_local]
        fallback = hcdoc.balanced(members)
        inc = {x["address"]: x.get("created_ms") or 0 for x in self.terms}
        tab = hcdoc.layout_key(machine, tab_local)
        space = hcdoc.layout_key(machine, hcdoc.identity("space", labels["herdr.space"]))
        for _ in range(8):
            cur = await self.hc.call("doc.get", {"name": "hc-tui"}) or {}
            doc = hcdoc.decode(cur.get("value"))
            hcdoc.apply_focus(doc, tab, space, fallback, inc, address)
            try:
                await self.hc.call("doc.set", {"name": "hc-tui", "value": doc, "version": cur.get("version", 0)})
                break
            except RpcError as e:
                if e.kind != "conflict":
                    raise
        else:
            raise RuntimeError("layout kept changing")
        # hc-tui 0.1.52+ reads `focus` from the layout only at start; a running one follows hc-tui-focus
        for _ in range(8):
            cur = await self.hc.call("doc.get", {"name": "hc-tui-focus"}) or {}
            req = {"schema": 1, "id": f"hop-{time.time_ns()}", "target": {"terminal": address}}
            try:
                await self.hc.call("doc.set", {"name": "hc-tui-focus", "value": req, "version": cur.get("version", 0)})
                return
            except RpcError as e:
                if e.kind != "conflict":
                    raise
        raise RuntimeError("focus request kept conflicting")

    # ---------- keys while picking
    def jump(self, i):
        """A space's key was typed: go at once. With tabs, keep the list a moment for a tab number."""
        stay = i < len(self.items) and len(self.items[i]["tabs"]) > 1
        if stay:
            self.cursor, self.waiting_tab = i, self.items[i]["key"]
            self.tab_timer = asyncio.get_running_loop().call_later(TABWAIT, lambda: self.spawn(self.leave()))
            self.draw()
        self.spawn(self.choose(i, stay=stay))

    def stop_waiting(self):
        if self.tab_timer:
            self.tab_timer.cancel()
        self.waiting_tab = self.tab_timer = None

    def tab_key(self, data):
        """The key after a jump to a space with tabs: its tab number, anything else just closes."""
        i, it = next(((i, it) for i, it in enumerate(self.items) if it["key"] == self.waiting_tab), (None, None))
        self.stop_waiting()
        if it and len(data) == 1 and data in "123456789" and int(data) <= len(it["tabs"]):
            self.spawn(self.choose(i, int(data) - 1))
        else:
            self.spawn(self.leave())

    def on_key(self):
        try:
            data = os.read(0, 64).decode(errors="replace")
        except OSError:
            return
        if self.mode != "pick":
            return
        n = len(self.listed())
        chars = data[1:] if data.startswith("\x1b") and len(data) == 2 and data[1].isalnum() else data
        if self.waiting_tab is not None:
            self.tab_key(chars)
            return
        seqs = {"\x1b[A": -1, "\x1bOA": -1, "\x1b[1;3A": -1, "\x1b[Z": -1, "\x10": -1,
                "\x1b[B": 1, "\x1bOB": 1, "\x1b[1;3B": 1, "\t": 1, "\x0e": 1, "k": -1, "j": 1}
        if data in seqs and n:
            self.cursor = (self.cursor + seqs[data]) % n
            self.draw()
        elif data in ("\r", "\n", "\x1b\r", "l"):
            self.spawn(self.choose(self.cursor))
        elif data in ("\x7f", "\x08", "\x1b\x7f"):
            self.typed = self.typed[:-1]
            self.draw()
        elif data in ("\x1b", "\x1b\x1b") and self.typed:
            self.typed = ""
            self.draw()
        elif data in ("\x1b", "\x03", "\x1b\x1b", "q", "h"):
            self.spawn(self.pick())  # toggles closed, focus goes back
        elif data == "p":
            self.spawn(self.open_perchd())
        elif data == "c":
            self.toggle_closed()
        elif chars.isalnum() and chars[0].isalpha():  # fast typing can deliver "o2" in one read
            for ch in chars:
                if self.waiting_tab is not None:
                    self.tab_key(ch)
                    break
                if ch.isalpha() and self.type_letter(ch) and self.waiting_tab is None:  # one-tab space: done
                    break

    def type_letter(self, ch):
        """Add a letter to the typed key; True when it names one space and we go there."""
        typed = self.typed + ch
        rows = self.listed()
        match = [i for i, it in enumerate(rows) if it["jump"].startswith(typed)]
        hit = next((i for i in match if rows[i]["jump"] == typed), None)
        if hit is not None:
            self.typed = ""
            self.jump(hit)
            return True
        self.typed = typed if match else ""
        self.draw()
        return False

    # ---------- socket server
    async def serve(self, reader, writer):
        try:
            cmd = (await reader.readline()).decode().strip()
        except Exception:  # noqa: BLE001
            writer.close()
            return
        if cmd == "bar":
            self.bars.add(writer)
            writer.write(self.bar_line().encode())
            try:
                await reader.read()  # until waybar goes away
            finally:
                self.bars.discard(writer)
                writer.close()
            return
        if cmd != "dump":
            log("cmd", cmd, self.mode)
        try:
            if cmd == "step":
                await self.step()
            elif cmd == "release":
                await self.release()
            elif cmd == "pick":
                await self.pick()
            elif cmd == "stop":
                asyncio.get_running_loop().stop()
            elif cmd == "dump":
                writer.write(json.dumps({"mode": self.mode, "hct": self.hct, "hct_title": self.hct_title,
                                         "me": self.me, "current": self.current_index(), "prev_space": self.prev_space,
                                         "items": [{"key": it["jump"], "name": it["name"], "state": it["state"],
                                                    "desc": it["desc"],
                                                    "tabs": [{"n": n + 1, "state": t["state"], "active": n == it["active"]}
                                                             for n, t in enumerate(it["tabs"])]}
                                                   for it in self.items]}, indent=1).encode())
                await writer.drain()
        except Exception as e:  # noqa: BLE001
            log(cmd, type(e).__name__, e)
        writer.close()

    async def main(self):
        if running():
            print("hop is already running")
            return
        try:
            os.unlink(SOCK)
        except FileNotFoundError:
            pass
        server = await asyncio.start_unix_server(self.serve, SOCK)
        os.chmod(SOCK, 0o600)
        loop = asyncio.get_running_loop()
        if self.tty:
            self.saved_tty = termios.tcgetattr(0)
            tty.setraw(0)
            loop.add_reader(0, self.on_key)
            loop.add_signal_handler(signal.SIGWINCH, self.draw)
        await self.find_me()
        if self.me:
            await self.hypr.dispatch(f"hl.dsp.window.move({{ workspace = \"special:hop\", follow = false, window = {lua_str('address:' + self.me)} }})")
        for c in await self.hypr.j("clients") or []:
            if self.is_hctui(c):
                self.hct, self.hct_title = c["address"], c.get("title") or ""
        self.spawn(self.hypr.events(self.on_hypr_event))
        self.spawn(self.hc_keepalive())
        log("started", "window", self.me, "hc-tui", self.hct)
        async with server:
            await asyncio.Event().wait()


def has_child(pid, name, depth=4):
    if not pid or depth == 0:
        return False
    try:
        kids = open(f"/proc/{pid}/task/{pid}/children").read().split()
    except OSError:
        return False
    for k in kids:
        try:
            if open(f"/proc/{k}/comm").read().strip() == name:
                return True
        except OSError:
            continue
        if has_child(k, name, depth - 1):
            return True
    return False


def notify(text):
    import subprocess
    subprocess.Popen(["notify-send", "-t", "3000", "hop", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def launch_hctui():
    import subprocess
    subprocess.Popen(["foot", "-e", "hc-tui"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def run():
    """Run the resident process in this terminal; the terminal mode is restored on exit."""
    hop = Hop()
    try:
        asyncio.run(hop.main())
    except (KeyboardInterrupt, RuntimeError):
        pass
    finally:
        if hop.tty and getattr(hop, "saved_tty", None):
            termios.tcsetattr(0, termios.TCSADRAIN, hop.saved_tty)
