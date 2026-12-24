"""perchd hub: project folders on every machine, their live and past agent sessions, and autorun.

Sessions of Claude Code and of other coding agents (agy, see harness.py) are listed alike; where another
agent has sessions an "agent" column names each row's agent, and what only Claude Code has (transcript
preview, move, inbox, autorun, tokens, accounts) stays Claude-only.

A project is a folder on one machine: the git root of a terminal's cwd, or the
cwd itself. Live terminals are grouped by folder whatever hc-tui space they
sit in. Home lists folders with live terminals, folders with interactive
Claude sessions in the last 14 days, and remembered folders seen in that time
(state/hub.json); `H` shows the older and forgotten ones too.

Screens: Projects (home) > Project, and Projects > Budget / Accounts.
With hc-tui running (or the herdr app, see hosts.toml `client`), Enter acts on its view: a live session is focused;
a past or new one opens as a new tab of the space holding most of the
folder's live terminals, else of the space it last opened in, else of a new
space named after the folder. Without either, the hub attaches in place. `--popup` is for an hc-tui popup key: a successful
Enter closes the hub. q closes it from any screen (except while typing in a text field), Esc only cancels,
and h / ← / Backspace go back. `--resident` (herdr app): q and a successful Enter hide the hub instead (they close the
app's peek) and reset it to the projects screen; it keeps its data and refreshes on the next key or focus-in.
`--window` is the same in its own foot window on Hyprland: hiding parks the window in special:perchd and
`perchd show` brings it to the active workspace (window.py). When
perchd's own source files changed since start, the hub exits instead of hiding, so the next start runs the new code.

Data comes from `perchd status/sessions` on each host (ssh or local) and from
hc on this machine; everything runs in async subprocesses after the first
paint, which comes from the cache of the previous run.
"""

import asyncio
import json
import os
import shlex
import sys
import time
import tomllib
from datetime import datetime, timezone

from rich.text import Text
from textual import events, work
from textual.coordinate import Coordinate
from textual.css.query import NoMatches
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import DataTable, Input, Static

from perchd import backend as hc
from perchd import core, harness, sessions, window
from perchd import folders as hubfolders
from perchd.folders import folder_name, host_of, is_home as folders_is_home, ts as _ts
from perchd.theme import THEME
from perchd.ui import (AMBER, BLUE, CYAN, DIM, FG, FG_DARK, LIVE_COLOR, LIVE_GLYPH, MAGENTA, RED, TEAL, Table,
                       mark_match, state_text, FilterLine, HelpScreen, InlinePrompt, KeyBar,
                       conv_text, LogScreen, ago, bar, crumb, limits_text, live_text, tokens,
                       CURSOR_BG, GREEN, HOP_GLYPH, WHITE, HopBar, cursor_mark, rule, short_ago)


HUB_DEFAULTS = {"hosts": ["local"], "remote_cmd": "~/.local/bin/perchd", "hc_cmd": "hc",
                "herdr_app_cmd": "herdr-app", "client": "auto", "projects_dir": "~/projects", "recent_days": 14,
                "sync_cmd": "rsync -a {path}/ {host}:{target}/"}


def load_hosts():
    """hosts.toml, the hub's own settings: hosts, remote perchd command, hc command and view settings."""
    p = core.dirs()[0] / "hosts.toml"
    cfg = tomllib.loads(p.read_text()) if p.exists() else {}
    return {**HUB_DEFAULTS, **cfg}


def plain(md):
    """Strip Markdown markup (emphasis, code fences, inline code, headings) for the preview."""
    import re
    md = re.sub(r"^```.*$\n?", "", md, flags=re.M)
    md = re.sub(r"^#{1,6}\s+", "", md, flags=re.M)
    md = re.sub(r"(\*\*|__)(.+?)\1", r"\2", md)
    return md.replace("`", "")


def slug(text, n=40):
    """'Omarchy agent accounts widget' -> 'omarchy-agent-accounts-widget' (a folder name)."""
    import re
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:n].rstrip("-") or "project"


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fmt_bytes(n):
    """12345678 -> '12 MB'."""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" or n >= 10 else f"{n:.1f} {unit}"
        n /= 1000


def short_path(path, width):
    """`~` for the home directory, and an ellipsis on the left when it does not fit (the end says most)."""
    import os
    home = os.path.expanduser("~")
    if path == home or path.startswith(home + "/"):
        path = "~" + path[len(home):]
    return path if len(path) <= width else "…" + path[-(width - 1):]


# ---------------------------------------------------------------- home
def row_harness(r):
    """Harness of a project-screen row (live, past or autorun run); Claude Code when the row does not say."""
    x = r.get("live") or r.get("past") or {}
    return harness.get(x.get("harness"))


def live_title(a, h):
    """Title of a live agent row. agy puts its conversation title in the status message; its terminal
    title is only user@host: path."""
    if h.name != "claude" and a.get("msg"):
        return a["msg"]
    return a.get("title") or a["agent"]


def prompts_text(s):
    """Preview of a past session without a transcript the hub reads: title and the prompts typed."""
    t = Text()
    if s.get("title"):
        t.append(s["title"], f"bold {FG}").append("\n\n")
    ps = s.get("prompts") or ([s["prompt"]] if s.get("prompt") else [])
    for p in ps:
        t.append("> ", BLUE).append(p.strip() + "\n\n", FG)
    if s.get("messages", 0) > len(ps):
        t.append(f"(last {len(ps)} of {s['messages']} prompts)\n", DIM)
    return t.append(f"Enter resumes it with {harness.get(s.get('harness')).label}", DIM)


class Overview(Static):
    """Compact top block: one line per account and one schedule line."""

    def render(self):
        app = self.app
        st = app.main_status()
        if not st:
            return Text("autorun: no data yet (first refresh running)", DIM)
        w = self.content_size.width
        bw = max(4, min(14, (w - 80) // 3))
        t = Text()
        for a in app.accounts()[:3]:
            name = app.acc_label(a["email"])[:22]
            t.append(f" {name:<22} ", f"bold {FG}")
            t.append("7d ", DIM).append_text(bar(a["d7"], 100, bw, a.get("expected"))).append(f" {a['d7'] or 0:>3.0f}%  ", FG)
            t.append("5h ", DIM).append_text(bar(a["h5"], 100, bw)).append(f" {a['h5'] or 0:>3.0f}%  ", FG)
            # The allowance limits autorun only: a quiet note, not a warning.
            allowed, used = a.get("allowed", a["cap"]), a["d7"] or 0
            t.append("autorun ", DIM)
            if a["eligible"]:
                t.append(f"{max(allowed - used, 0):.0f}% left", DIM)
            elif "allowance" in (a["reason"] or ""):
                t.append(f"waits (allowance {allowed:g}%)", DIM)
            else:
                t.append(a["reason"] or "waits", DIM)
            t.append("\n")
        c = st["config"]
        t.append(" autorun ", DIM).append(f"{c['start_time']}–{c['end_time']}  ", FG)
        runs = [(h, rs) for h in app.online() if (rs := hubfolders.runs_of(app.data[h]["status"]))]
        if c.get("paused"):
            t.append("paused on all machines", AMBER)
        elif runs:
            t.append("● ", BLUE)
            for i, (h, rs) in enumerate(runs):
                t.append(" · " if i else "", DIM)
                t.append(f"running {', '.join(str(r.get('project')) for r in rs)} on ", FG).append(h, CYAN)
                if len(rs) == 1:
                    t.append(f" for {ago(rs[0].get('started'))}", DIM)
        elif st["window"]["inside"]:
            t.append("in window", TEAL).append(f" · next: {st['decision']['reason']}", DIM)
        else:
            m = st["window"]["opens_in_min"]
            t.append("idle", FG).append(f" · starts in {m // 60}h {m % 60}m", DIM)
        no_timer = [h for h in app.online() if app.data[h]["status"].get("timer") is False
                    and any(p.get("marked", True) for p in app.data[h]["status"]["projects"])]
        if no_timer:
            t.append(" · ", DIM).append(f"no timer on {', '.join(no_timer)}: autorun projects there never run", AMBER)
        for h, why in app.host_problems():
            t.append("\n ").append(f"{h}: {why}", DIM)
        return t


def past_end(app, h, run):
    """The run window's end time on host `h` when a run started by hand is past it, else None."""
    st = (app.data.get(h) or {}).get("status") or {}
    return None if not run or not run.get("manual") or st.get("window", {}).get("inside", True) else st["config"]["end_time"]


def inbox_cells(r, path_width, query=""):
    """Cells of one inbox session row: title, note / suggestion / prompt, machine, live state, age."""
    lv = r["live"]
    path = Text()
    if r["note"]:
        path.append(r["note"] + "  ", AMBER)
    if r.get("suggest"):
        path.append(f"→ {folder_name(r['suggest'])}?  ", TEAL)
    if r["title"] and r["prompt"]:
        path.append(r["prompt"], DIM)
    path.truncate(path_width, overflow="ellipsis")
    title = Text(r["title"] or r["prompt"] or r["sid"][:8], FG if lv else FG_DARK, overflow="ellipsis", no_wrap=True)
    return [mark_match(title, query),
            path, Text(r["machine"] or "local", CYAN if lv else DIM),
            live_text([lv]) if lv else Text("closed", DIM),
            Text("now" if lv else ago(r["seen"]), DIM)]


def query_parts(app, text):
    """(machines named by @words or None, the other words joined) of a filter text."""
    words = text.lower().split()
    at = [w[1:] for w in words if w.startswith("@") and len(w) > 1]
    machines = [h for h in app.hosts if any(h.lower().startswith(a) for a in at)] if at else None
    return machines, " ".join(w for w in words if not w.startswith("@")), bool(at)


_SEPS = str.maketrans("", "", "-_. ")


def fuzzy(q, name, *also, tags=()):
    """True when every word of `q` is in `name` in order (other letters between), a substring of `also`,
    or one of `tags` (whole words, such as the agents that worked in a folder)."""
    name, also, tags = name.lower(), [(x or "").lower() for x in also], {t.lower() for t in tags if t}
    for w in q.lower().split():
        if w in tags or any(w in x for x in also):
            continue
        w = w.translate(_SEPS)  # just-analyze finds just_analyze
        it = iter(name)
        if not all(c in it for c in w):
            return False
    return True


class InboxRows:
    """Inbox session rows and their keys, shared by the home screen (search hits) and InboxScreen.

    The screen has `rows` (row keys, in table order), `irows` (row key -> inbox_rows() dict)
    and a DataTable, and calls `refresh_view` to redraw.
    """

    irows: dict = {}

    def inbox_cur(self):
        """The inbox session under the cursor (see AutorunApp.inbox_rows), or None."""
        t = self.query_one(DataTable)
        return self.irows.get(self.rows[t.cursor_row]) if 0 <= t.cursor_row < len(self.rows) else None

    def inbox_select(self, machines, q, show_all, only_closed):
        """(rows to list, number folded away): sessions that match the filter.

        Closed ones older than recent_days or marked done are folded unless `show_all`.
        """
        app = self.app
        ib, older = [], 0
        cutoff = time.time() - app.RECENT_DAYS * 86400
        for r in app.inbox_rows():
            if machines is not None and r["host"] not in machines:
                continue
            if only_closed and r["live"]:
                continue
            if q and not any(q in (x or "").lower() for x in (r["title"], r["prompt"], r["note"])):
                continue
            if not r["live"] and (_ts(r["seen"]) < cutoff or r["sid"] in app.mem["done"]) and not show_all:
                older += 1
                continue
            ib.append(r)
        return ib, older

    def check_action(self, action, parameters):
        """Enter in an inline prompt submits the prompt, it does not open the row."""
        return not (action in ("open", "jump") and isinstance(getattr(self.app.focused, "parent", None), InlinePrompt))

    def open_inbox(self, r):
        """Enter on an inbox row: focus the live session, or resume the past one."""
        if r["live"]:
            return self.app.jump(r["folder_key"], r["live"])
        self.app.resume(r["folder_key"], {"id": r["sid"], "profile_account": (r["s"] or {}).get("profile_account")})

    def action_note(self):
        r = self.inbox_cur()
        if r:
            self.app.edit_note(r["sid"], self.refresh_view)

    def action_move(self):
        r = self.inbox_cur()
        if r:
            self.app.move_flow(r["folder_key"], r["live"], r["s"])

    def action_kill(self):
        r = self.inbox_cur()
        if not r or not r["live"]:
            return
        a = r["live"]
        if a["state"] != "idle":
            return self.app.notify(f"{a['target']} is {a['state']}; wait until it is idle", severity="warning")
        self.app.ask(f"kill {a['target']} ({r['title'] or r['sid'][:8]})?", lambda: self.app.kill(a["target"]))

    def action_suggest(self):
        r = self.inbox_cur()
        if not r or not r.get("suggest"):
            return
        if r["live"] and r["live"]["state"] != "idle":
            return self.app.notify(f"{r['live']['target']} is {r['live']['state']}; it moves only when idle",
                                   severity="warning")
        self.app.confirm_move(r["folder_key"], r["sid"], r["machine"], r["suggest"], r["live"], r["s"])

    def action_promote(self):
        """P: make an inbox session a project: name, path, git init?, then move it there and resume it."""
        r = self.inbox_cur()
        if not r:
            return
        if r["live"] and r["live"]["state"] != "idle":
            return self.app.notify(f"{r['live']['target']} is {r['live']['state']}; it moves only when idle",
                                   severity="warning")
        app = self.app

        def go(path, git):
            app.move_session(r["folder_key"], r["sid"], path, r["live"], r["s"], mkdir=True, git_init=git, resume=True)

        def got_path(path):
            if path:
                app.ask(f"git init {path}?", lambda: go(path, True), lambda: go(path, False))

        def got_name(name):
            if name:
                app.prompt(f"path on {r['machine'] or 'local'}: ", f"{app.projects_dir.rstrip('/')}/{name}", got_path)
        app.prompt("promote to project · name: ", slug(r["title"] or r["prompt"] or r["sid"][:8]), got_name)

    def inbox_done(self, r):
        """x on an inbox row: hide a closed session from the inbox (H shows it, x again brings it back)."""
        done = self.app.mem["done"]
        if r["live"]:
            return self.app.notify("this session is still running; K kills it first", severity="warning")
        if done.pop(r["sid"], None):
            self.app.notify(f"back in the inbox: {r['title'] or r['sid'][:8]}")
        else:
            done[r["sid"]] = now_iso()
            self.app.notify(f"done: {r['title'] or r['sid'][:8]} (H shows it, x brings it back)")
        self.app.save_mem()
        self.refresh_view()

    def inbox_keys(self, ib):
        """Key bar items for the inbox session `ib` under the cursor."""
        k = [("N", "note"), ("P", "promote to project")]
        if ib.get("suggest"):
            k.append((">", f"move to {folder_name(ib['suggest'])}"))
        k.append(("M", "move"))
        if ib["live"] and ib["live"]["state"] == "idle":
            k.append(("K", "kill"))
        if not ib["live"]:
            k.append(("x", "unhide" if ib["sid"] in self.app.mem["done"] else "done (hide)"))
        return k

    def action_machine(self, i):
        """0: all machines; 1-9: the i-th host in hosts.toml; the active one again: all."""
        if i and i > len(self.app.hosts):
            return self.app.notify(f"hosts.toml has {len(self.app.hosts)} machines")
        m = self.app.hosts[i - 1] if i else None
        self.machine = None if m == self.machine else m
        try:
            core.state("hub_view.json").write_text(json.dumps({"machine": self.machine}))
        except OSError:
            pass
        self.refresh_view()

    def action_cursor(self, d):
        """j/k: next or previous row, skipping the section headings."""
        t = self.query_one(DataTable)
        i = t.cursor_row + d
        while 0 <= i < len(self.rows) and self.rows[i].startswith("hdr:"):
            i += d
        if 0 <= i < len(self.rows):
            self.moved = True
            t.move_cursor(row=i)

    FILTER_MOVE = {"up": -1, "down": 1, "alt+k": -1, "alt+j": 1}  # in herdr, alt+j/k move panes

    def on_key(self, ev):
        """While typing in the filter, up/down and alt+j/k move the cursor in the results."""
        if ev.key in self.FILTER_MOVE and self.query_one("#filter").has_focus:
            ev.stop()
            ev.prevent_default()
            return self.action_cursor(self.FILTER_MOVE[ev.key])
        if ev.key in ("up", "down", "pageup", "pagedown", "home", "end"):
            self.moved = True

    def on_click(self, ev):
        self.moved = True

    def action_filter(self):
        self.query_one(FilterLine).open()

    def on_descendant_focus(self):
        self.query_one(KeyBar).sync()

    def on_descendant_blur(self):
        self.query_one(KeyBar).sync()

    def on_input_changed(self, ev: Input.Changed):
        if ev.input.id == "filter":
            self.query_text = ev.value.strip()
            self.moved = False
            self.refresh_view()

    def on_data_table_row_highlighted(self, ev):
        self.query_one(KeyBar).sync()

    def on_screen_resume(self):
        self.refresh_view()

    def on_resize(self, ev):
        self.refresh_view()


class HomeScreen(InboxRows, Screen):
    """Project folders on all machines, waiting-for-you first; recent closed ones dimmed below.

    The inbox is one summary line above the projects table (click it or press `i` to open InboxScreen);
    a filter text also lists the matching inbox sessions at the top of the table.
    """

    BINDINGS = [
        Binding("enter", "open", "open", priority=True), Binding("slash", "filter", "filter", key_display="/"),
        Binding("m", "app.mark", "mark"), Binding("x", "forget", "forget"), Binding("H", "hidden", "hidden"),
        Binding("o", "only_closed", "only closed"), Binding("a", "only_autorun", "only autorun"),
        Binding("e", "app.project_form", "edit"),
        Binding("i", "inbox", "inbox"),
        Binding("j", "cursor(1)", show=False), Binding("k", "cursor(-1)", show=False),
        Binding("l,right", "sessions", show=False),
        Binding("minus", "app.prio(-5)", "prio"), Binding("plus,equals_sign", "app.prio(5)", "", show=False),
        Binding("r", "app.run_now", "run"), Binding("b", "app.budget", "budget"), Binding("c", "app.accounts", "accounts"),
        Binding("s", "app.settings", "settings"), Binding("S", "app.edit_config", show=False),
        Binding("space", "app.toggle_project", "pause", show=False), Binding("u", "app.unblock", "unblock", show=False),
        Binding("w", "app.answer_blocked", "answer", show=False),
        Binding("A", "app.cycle_account", "account", show=False), Binding("L", "app.show_log", "log", show=False),
        Binding("p", "app.pause_all", "pause all", show=False),
        Binding("R", "app.refresh", "refresh", show=False), Binding("escape", "escape", show=False),
        *(Binding(str(i), f"machine({i})", show=False) for i in range(10)),
        Binding("N", "note", show=False), Binding("P", "promote", show=False), Binding("M", "move", show=False),
        Binding("T", "handoff", show=False),
        Binding("greater_than_sign", "suggest", show=False), Binding("K", "kill", show=False),
    ]

    @property
    def KEYS(self):
        """Only the keys that apply to the cursor row and the current view."""
        sp = self.space()
        _, p = self.app.marked(sp) if sp else (None, None)
        ib = self.inbox_cur()
        k = [("j k", "move")] if sp or ib else []
        if sp:
            k += [("⏎", "latest"), ("l", "sessions")]
        elif ib:
            k.append(("l ⏎", "open"))
        if ib:
            k += self.inbox_keys(ib)
        k += [("i", "inbox"), ("/", "filter"), ("o", "all" if self.only_closed else "only closed"),
              ("a", "all" if self.only_autorun else "only autorun")]
        if len(self.app.hosts) > 1:
            k.append((f"0-{min(9, len(self.app.hosts))}", "machine"))
        if self.query_text or self.query_one(FilterLine).display:
            k.append(("esc", "cancel filter"))
        if sp:
            k.append(("m", "unmark" if p else "mark for autorun"))
            if not self.app.live.get(sp["key"]):
                k.append(("x", "forget"))
            if len(self.app.hosts) > 1:
                k.append(("T", "send to machine"))
        if self.hidden or self.show_all:
            k.append(("H", "recent only" if self.show_all else "show hidden"))
        if p:
            k += [("- +", "prio"), ("spc", "pause"), ("r", "run"), ("e", "edit")]
            if p.get("blocked"):
                k += [("u", "unblock"), ("w", "answer")]
            k += [("A", "account"), ("L", "log")]
        elif sp and self.app.known(sp)[1]:
            k.append(("r", "run"))
        return k + [("b", "budget"), ("c", "accounts"), ("s", "settings"), ("S", "edit config"), ("p", "pause all"),
                    ("q", "close")]

    HELP = [("move", [("j k", "move"), ("⏎", "latest session of the folder"), ("l →", "its sessions"),
                      ("/", "filter (@machine; in it ↑↓ or alt+j/k move, ⏎ opens)"), ("0-9", "one machine, 0 = all"),
                      ("esc", "stop typing, then clear the filter")]),
            ("this row", [("m", "mark or unmark for autorun"), ("x", "forget a closed folder"),
                          ("T", "send the project (folder and sessions) to another machine"), ("- +", "priority"),
                          ("space", "pause"), ("r", "run now"), ("e", "edit"), ("u", "unblock"), ("w", "answer a blocked project"),
                          ("A", "account"),
                          ("L", "log of the last run")]),
            ("inbox row", [("N", "note"), ("P", "promote to project"), ("M", "move to a machine"), ("K", "end idle session"),
                           (">", "suggest a project")]),
            ("view", [("i", "inbox"), ("o", "only closed"), ("a", "only autorun"), ("H", "hidden folders")]),
            ("more", [("b", "budget"), ("c", "accounts"), ("s", "settings"), ("S", "edit config files"),
                      ("p", "pause all"), ("R", "refresh"), ("q", "close the hub")])]

    rows: list = []
    query_text = ""
    show_all = False
    only_closed = False
    only_autorun = False
    machine = None  # hosts.toml name shown alone (number keys, or @name in the filter), None = all
    hidden = 0
    moved = False  # the user moved the cursor: refreshes keep it on its row, else it stays on the first project

    def compose(self) -> ComposeResult:
        yield Static(id="crumb", classes="top")
        yield Overview(id="overview")
        with Vertical(id="projbox"):  # the box with the title; the strip and the table share it
            yield FilterLine()
            yield Static(id="inbox-sum")
            yield Static(id="proj-sum")
            yield Table(id="projects")
        yield KeyBar()

    def on_mount(self):
        self.rows: list[str] = []
        try:  # the last machine filter, kept across popup openings
            m = json.loads(core.state("hub_view.json").read_text()).get("machine")
            self.machine = m if m in self.app.hosts else None
        except (OSError, ValueError, AttributeError):
            pass
        self.width_ = 0
        self.refresh_view()
        self.query_one(DataTable).focus()

    def columns(self, width, agent=False):
        """(key, title, width) with the name and path columns taking the spare room; `agent` adds that column."""
        fixed = [("machine", "machine", 8), *([("agent", "agent", 10)] if agent else []), ("live", "live", 30),
                 ("seen", "seen", 7), ("today", "today", 6), ("prio", "prio", 4), ("autorun", "autorun", 12)]
        spare = width - 4 - sum(w + 2 for _, _, w in fixed) - 4 - 3   # 3: the row-label accent column
        name = max(12, min(24, spare // 2))
        return [("name", "project", name), ("path", "path", max(10, spare - name))] + fixed

    def inbox_summary(self, machines):
        """The one inbox line: counts of the sessions on the machines shown (done and older ones left out)."""
        ib, _ = self.inbox_select(machines, "", False, False)
        live = [r["live"] for r in ib if r["live"]]
        t = Text(f"{len(ib)} session{'s' if len(ib) != 1 else ''}", FG)
        t.append(f", {len(live)} live", FG if live else DIM)
        for state, color in (("waiting", AMBER), ("working", BLUE)):
            n = sum(1 for a in live if a["state"] == state)
            if n:
                t.append(f" ({n} {state})" if len(live) == n else f", {n} {state}", color)
        return t

    def refresh_view(self):
        app = self.app
        n_on = sum(1 for h in app.hosts if app.data[h]["ok"])
        upd = f"updated {int(time.time() - app.updated)}s ago" if app.updated else "loading"
        head = crumb("projects", right=f"{n_on}/{len(app.hosts)} machines online · {upd}")
        if self.machine:
            head.append(f"   showing only {self.machine}: 0 shows all", f"bold {AMBER}")
        self.query_one("#crumb", Static).update(head)
        self.query_one(Overview).refresh(layout=True)
        t = self.query_one(DataTable)
        folders = app.folder_rows()
        agent = any(h is not harness.CLAUDE for sp in folders if sp["visible"] or self.show_all
                    for h in app.harnesses_in(sp))  # with Claude Code alone the column says nothing
        cols = self.columns(self.size.width, agent)
        keep = self.rows[t.cursor_row] if self.moved and 0 <= t.cursor_row < len(self.rows) else None
        if self.width_ != (cols[0][2], cols[1][2], agent):
            t.clear(columns=True)
            for k, title, w in cols:
                t.add_column(title, key=k, width=w)
            self.width_ = (cols[0][2], cols[1][2], agent)
        t.clear()
        self.rows = []
        machines, q, at = query_parts(app, self.query_text)
        if self.machine and not at:
            machines = [self.machine]
        hidden = 0
        self.irows = {}
        ib, older = self.inbox_select(machines, q, self.show_all, self.only_closed) if q else ([], 0)
        hidden += older
        strip = self.query_one("#inbox-sum", Static)
        has_inbox = bool(app.inbox_rows() or app.inbox)
        strip.display = has_inbox
        if has_inbox:
            line = Text("inbox ", f"bold {MAGENTA}").append("(", DIM).append("i", BLUE).append(" opens)  ", DIM)
            line.append_text(self.inbox_summary(machines))
            strip.update(line)
        if ib:  # filter hits: the matching sessions on top, under a small heading
            t.add_row(Text("inbox", f"bold {MAGENTA}"), *[""] * (len(cols) - 1))
            self.rows.append("hdr:inbox")
            for r in ib:
                cells = inbox_cells(r, cols[1][2], q)
                if agent:
                    cells.insert(3, "")
                t.add_row(*cells, "", "", "")
                self.rows.append(r["key"])
                self.irows[r["key"]] = r
            t.add_row(Text("projects", f"bold {MAGENTA}"), *[""] * (len(cols) - 1))
            self.rows.append("hdr:projects")
        n_proj = n_live = 0
        base = [self.machine] if self.machine and not at else None  # machines listed without the filter
        total = len(self.inbox_select(base, "", self.show_all, self.only_closed)[0]) if q else 0
        for sp in folders:
            if app.in_inbox(sp):
                continue
            if self.only_autorun and not app.marked(sp)[1]:
                continue
            if not sp["visible"] and not self.show_all and not self.only_autorun:
                hidden += 1
                continue
            run = sp.get("autorun")
            live = sp.get("agents") is not None or bool(run)
            if self.only_closed and live:
                continue
            total += base is None or host_of(sp["machine"]) in base
            if machines is not None and host_of(sp["machine"]) not in machines:
                continue
            if q and not fuzzy(q, sp["name"], sp["path"], tags=app.harness_tags(sp)):
                continue
            h, p = app.marked(sp)
            s = app.summ.get(h, {}).get(p["name"], {}) if p else {}
            dim = None if live else DIM
            st = (p["state"] if app.data[h]["ok"] is not False else "offline") if p else None
            gone = "forgotten" if sp.get("forgotten") else "closed"
            cells = [mark_match(Text(sp["name"], dim or FG), q), Text(short_path(sp["path"], cols[1][2]), DIM),
                     Text(sp["machine"] or "local", dim or CYAN),
                     *([Text(" ".join(h.name for h in app.harnesses_in(sp)), dim or FG)] if agent else []),
                     self.live_cell(sp["agents"], run, past_end(app, h, run)) if live else Text(gone, DIM),
                     Text("now" if live else ago(sp.get("seen")), DIM),
                     Text(tokens(s.get("tokens_today")), dim or FG) if p else Text(""),
                     Text(f"{p['priority']:>3}", FG) if p else Text(""),
                     state_text(st) if st else Text("")]
            t.add_row(*cells)
            self.rows.append(sp["key"])
            n_proj += 1
            n_live += live
        line = Text("projects  ", f"bold {MAGENTA}").append(f"{n_proj} folder{'s' if n_proj != 1 else ''}", FG)
        self.query_one("#proj-sum", Static).update(line.append(f", {n_live} live", FG if n_live else DIM))
        t.commit()
        self.query_one(FilterLine).count(len(ib) + n_proj, total)
        if keep in self.rows:
            t.move_cursor(row=self.rows.index(keep))
        else:  # the first row that is not a heading
            t.move_cursor(row=next((i for i, k in enumerate(self.rows) if not k.startswith("hdr:")), 0))
            t.scroll_to(y=0, animate=False)
        self.hidden = hidden
        extra = ([f"[bold {AMBER}]only {', '.join(machines) or 'no machine'} (0 shows all)[/]"]
                 if machines is not None else []) + (["closed only"] if self.only_closed else []) + (["autorun only"] if self.only_autorun else [])
        box = self.query_one("#projbox")
        box.border_title = " · ".join(extra)  # only while a filter is on
        box.border_subtitle = ("" if self.query_text else
                             "no project folders yet" if not self.rows else
                             f"{hidden} older or forgotten hidden (H shows them)" if hidden else "")
        self.query_one(KeyBar).sync()

    @staticmethod
    def live_cell(agents, run, past=None):
        """Live column: the hc agents, with a running autorun as a working session ("● autorun").

        A run started by hand gets "by hand", or "by hand, past 05:00" when `past` (the window end) is set.
        """
        if not run:
            return live_text(agents) if agents else Text("shell only", DIM)
        wait = [a for a in agents or [] if a["state"] == "waiting"]
        rest = [a for a in agents or [] if a["state"] != "waiting"]
        t = live_text(wait).append("  ") if wait else Text()
        t.append(f"{LIVE_GLYPH['working']} ", LIVE_COLOR["working"]).append("autorun", FG)
        if run.get("manual"):
            t.append(f" by hand, past {past}" if past else " by hand", DIM)
        return t.append("  ").append_text(live_text(rest)) if rest else t

    def space(self):
        t = self.query_one(DataTable)
        return self.app.mem["folders"].get(self.rows[t.cursor_row]) if 0 <= t.cursor_row < len(self.rows) else None

    def on_click(self, ev):
        super().on_click(ev)
        if ev.widget is not None and ev.widget.id == "inbox-sum":
            self.action_inbox()

    def action_inbox(self):
        self.app.push_screen(InboxScreen())

    def action_handoff(self):
        """T: send the project on the selected row (folder and sessions) to another machine."""
        sp = self.space()
        if sp:
            self.app.handoff(sp["key"])

    def action_hidden(self):
        if not (self.hidden or self.show_all):
            return self.app.notify("nothing is hidden")
        self.show_all = not self.show_all
        self.refresh_view()

    def action_only_closed(self):
        """o: show only folders without a live terminal (combines with the text filter)."""
        self.only_closed = not self.only_closed
        self.refresh_view()

    def action_only_autorun(self):
        """a: show only folders marked for autorun, hidden ones too (combines with the other filters)."""
        self.only_autorun = not self.only_autorun
        self.refresh_view()

    def current(self):
        """(host, autorun project) of the cursor row, (None, None) when it is not marked."""
        sp = self.space()
        return self.app.marked(sp) if sp else (None, None)

    def action_open(self):
        """Enter: the folder's latest session (see AutorunApp.open_latest); an inbox row opens as before.
        Also while typing in the filter: it opens the selected result."""
        sp = self.space()
        if sp:
            return self.app.open_latest(sp["key"])
        r = self.inbox_cur()
        if r:
            self.open_inbox(r)

    def action_sessions(self):
        """l, right: the folder's session list; an inbox row opens as before."""
        sp = self.space()
        if sp:
            return self.app.push_screen(ProjectScreen(sp["key"]))
        r = self.inbox_cur()
        if r:
            self.open_inbox(r)

    def action_escape(self):
        line = self.query_one(FilterLine)
        if line.typing() and self.query_text:  # like nvim: Esc leaves typing, the filter stays
            self.query_one(DataTable).focus()
            return self.query_one(KeyBar).sync()
        if self.query_text or line.display:
            line.close()
            self.query_text = ""
            self.moved = False
            self.query_one(DataTable).focus()
            self.refresh_view()

    def action_forget(self):
        r = self.inbox_cur()
        if r:
            return self.inbox_done(r)
        sp = self.space()
        if not sp:
            return
        if self.app.live.get(sp["key"]):
            return self.app.notify("this folder has live terminals; only closed folders can be forgotten",
                                   severity="warning")
        sp["forgotten"] = now_iso()
        self.app.save_mem()
        self.app.notify(f"forgot {sp['name']} (it comes back with a new session there; H shows it)")
        self.refresh_view()


class InboxScreen(InboxRows, Screen):
    """Every inbox session on the machines shown: live first, then the newest closed ones."""

    BINDINGS = [
        Binding("enter", "open", "open", priority=True), Binding("l,right", "open", show=False),
        Binding("h,left", "back", show=False), Binding("slash", "filter", "filter", key_display="/"),
        Binding("j", "cursor(1)", show=False), Binding("k", "cursor(-1)", show=False),
        Binding("x", "forget", show=False), Binding("H", "hidden", show=False), Binding("o", "only_closed", show=False),
        Binding("N", "note", show=False), Binding("P", "promote", show=False), Binding("M", "move", show=False),
        Binding("greater_than_sign", "suggest", show=False), Binding("K", "kill", show=False),
        Binding("R", "app.refresh", show=False), Binding("escape", "escape", show=False),
        *(Binding(str(i), f"machine({i})", show=False) for i in range(10)),
    ]

    HELP = [("move", [("j k", "move"), ("l → ⏎", "open"), ("h ← ⌫", "back"),
                      ("/", "filter (@machine; in it ↑↓ or alt+j/k move, ⏎ opens)"),
                      ("0-9", "one machine, 0 = all"), ("esc", "stop typing, then clear the filter")]),
            ("this row", [("N", "note"), ("P", "promote to project"), ("M", "move to a machine"), ("K", "end idle session"),
                          (">", "suggest a project"), ("x", "forget")]),
            ("view", [("o", "only closed"), ("H", "hidden sessions")]),
            ("more", [("R", "refresh"), ("q", "close the hub")])]

    rows: list = []
    query_text = ""
    show_all = False
    only_closed = False
    machine = None
    hidden = 0
    moved = False

    @property
    def KEYS(self):
        ib = self.inbox_cur()
        k = [("j k", "move"), ("l ⏎", "open")] if ib else []
        k.append(("h ⌫", "back"))
        if ib:
            k += self.inbox_keys(ib)
        k += [("/", "filter"), ("o", "all" if self.only_closed else "only closed")]
        if len(self.app.hosts) > 1:
            k.append((f"0-{min(9, len(self.app.hosts))}", "machine"))
        if self.query_text or self.query_one(FilterLine).display:
            k.append(("esc", "cancel filter"))
        if self.hidden or self.show_all:
            k.append(("H", "recent only" if self.show_all else "show hidden"))
        return k + [("q", "close")]

    def compose(self) -> ComposeResult:
        yield Static(id="crumb", classes="top")
        yield FilterLine()
        yield Table(id="inbox")
        yield KeyBar()

    def on_mount(self):
        self.rows: list[str] = []
        self.irows = {}
        home = next(s for s in self.app.screen_stack if isinstance(s, HomeScreen))
        self.machine = home.machine
        self.width_ = 0
        self.refresh_view()
        self.query_one(DataTable).focus()

    def columns(self, width):
        fixed = [("machine", "machine", 8), ("live", "live", 18), ("seen", "seen", 7)]
        spare = width - 4 - sum(w + 2 for _, _, w in fixed) - 4 - 3
        name = max(12, min(40, spare // 2))
        return [("name", "session", name), ("path", "note / suggestion / first prompt", max(10, spare - name))] + fixed

    def refresh_view(self):
        app = self.app
        self.query_one("#crumb", Static).update(crumb("inbox"))
        t = self.query_one(DataTable)
        cols = self.columns(self.size.width)
        if self.width_ != (cols[0][2], cols[1][2]):
            t.clear(columns=True)
            for k, title, w in cols:
                t.add_column(title, key=k, width=w)
            self.width_ = (cols[0][2], cols[1][2])
        keep = self.rows[t.cursor_row] if 0 <= t.cursor_row < len(self.rows) else None
        t.clear()
        self.rows, self.irows = [], {}
        machines, q, at = query_parts(app, self.query_text)
        if self.machine and not at:
            machines = [self.machine]
        ib, older = self.inbox_select(machines, q, self.show_all, self.only_closed)
        for r in ib:
            t.add_row(*inbox_cells(r, cols[1][2], q))
            self.rows.append(r["key"])
            self.irows[r["key"]] = r
        if older:
            t.add_row(Text(f"+{older} more", DIM), Text("H shows them", DIM), *[""] * (len(cols) - 2))
            self.rows.append("hdr:older")
        t.commit()
        base = [self.machine] if self.machine and not at else None
        self.query_one(FilterLine).count(len(ib), len(self.inbox_select(base, "", self.show_all, self.only_closed)[0]))
        if keep in self.rows:
            t.move_cursor(row=self.rows.index(keep))
        elif self.rows:
            t.move_cursor(row=0)
        self.hidden = older
        extra = ([f"[bold {AMBER}]only {', '.join(machines) or 'no machine'} (0 shows all)[/]"]
                 if machines is not None else []) + (["closed only"] if self.only_closed else [])
        t.border_title = " · ".join(["inbox", *extra])
        folders_ = sorted({r["inbox"] for r in ib})
        t.border_subtitle = ("" if self.query_text else
                             " · ".join(short_path(x, 40) for x in folders_) if ib else "no inbox sessions")
        self.query_one(KeyBar).sync()

    def action_back(self):
        self.app.pop_screen()

    def action_hidden(self):
        if not (self.hidden or self.show_all):
            return self.app.notify("nothing is hidden")
        self.show_all = not self.show_all
        self.refresh_view()

    def action_only_closed(self):
        self.only_closed = not self.only_closed
        self.refresh_view()

    def action_open(self):
        r = self.inbox_cur()
        if r:
            self.open_inbox(r)

    def action_escape(self):
        """Esc cancels an active filter first, then goes back."""
        line = self.query_one(FilterLine)
        if line.typing() and self.query_text:  # like nvim: Esc leaves typing, the filter stays
            self.query_one(DataTable).focus()
            return self.query_one(KeyBar).sync()
        if self.query_text or line.display:
            line.close()
            self.query_text = ""
            self.query_one(DataTable).focus()
            self.refresh_view()
        else:
            self.action_back()

    def action_forget(self):
        r = self.inbox_cur()
        if r:
            self.inbox_done(r)

# ---------------------------------------------------------------- project
def activity_lines(act, width, shown=5):
    """The autorun section's lines on a run's subagents (running ones listed) and its own last tool call."""
    def line(left, age):
        left.truncate(max(0, width - 6), overflow="ellipsis", pad=True)
        return left.append(f"{age:>6}", DIM)

    agents, main, out = act.get("agents") or [], act.get("main") or {}, []
    if agents:
        running = [a for a in agents if a["state"] == "running"]
        out.append(Text("agents  ", DIM).append(f"{len(running)} running · {len(agents) - len(running)} done", DIM))
        desc_w = max(12, min(36, width * 35 // 100))
        for a in running[:shown]:
            desc = Text(a["desc"].replace("\n", " "), FG)
            desc.truncate(desc_w, overflow="ellipsis", pad=True)
            model = next((m for m in ("opus", "sonnet", "haiku", "fable") if m in a["model"]), a["model"])
            left = Text("  ").append_text(desc).append(f"  {model[:6]:<6}  {a['tool']}  {a['detail']}", DIM)
            out.append(line(left, short_ago(a["at"])))
        if len(running) > shown:
            out.append(Text(f"  +{len(running) - shown} more", DIM))
    if main:
        out.append(line(Text(f"main    last: {main['tool']} {main['detail']}", DIM), short_ago(main["at"])))
    return out


class ProjectScreen(Screen):
    """One project folder in hop's style: live and past sessions (a letter opens one), the conversation
    of the cursor row and, below it, the autorun state."""

    BINDINGS = [
        Binding("enter", "jump", "jump", priority=True),
        Binding("j", "cursor(1)", show=False), Binding("k", "cursor(-1)", show=False),
        Binding("l,right", "jump", show=False), Binding("h,left", "back", show=False),
        Binding("n", "new", "new session"), Binding("t", "new_other", "other agent", show=False),
        Binding("K", "kill", "kill"), Binding("N", "note", "note"),
        Binding("M", "move", "move"), Binding("T", "handoff", "send project", show=False),
        Binding("m", "app.mark", "mark"), Binding("r", "app.run_now", "autorun now"),
        Binding("minus", "app.prio(-5)", "prio"), Binding("plus,equals_sign", "app.prio(5)", "", show=False),
        Binding("space", "app.toggle_project", "pause"), Binding("u", "app.unblock", "unblock"),
        Binding("w", "app.answer_blocked", "answer"),
        Binding("e", "app.project_form", "edit"), Binding("L", "app.show_log", "last run"),
        Binding("A", "app.cycle_account", "account", show=False), Binding("R", "reload", "refresh", show=False),
        Binding("v", "raw", "raw screen", show=False), Binding("c", "more", "more", show=False),
        Binding("pageup", "page(-1)", show=False, priority=True), Binding("pagedown", "page(1)", show=False, priority=True),
    ]
    raw = False  # v: live sessions show the terminal screen instead of the conversation
    show_all = False  # c: every past session, not only the newest PAST_SHOWN
    PAST_SHOWN = 6
    LETTERS = "asdfgyiopzxb"  # row letters: none of them is an action key of this screen

    @property
    def FOOT(self):
        """The help line: the main keys only, `?` lists all of them."""
        p = self.current()[1]
        k = [("key", "open")] if self.letters else []
        k += [("j/k", "move"), ("n", "new")]
        k += [("r", "autorun now"), ("spc", "pause")] if p else [("m", "mark for autorun")]
        if not p and self.sp and self.app.known(self.sp)[1]:
            k.append(("r", "autorun now"))
        if p and p.get("blocked"):
            k += [("w", "answer"), ("u", "unblock")]
        return k + [("?", "keys"), ("h", "back"), ("q", "hide" if self.app.resident else "close")]

    HELP = [("move", [("a s d …", "open the row with that letter"), ("j k", "move"), ("l → ⏎", "open"),
                      ("h ← ⌫", "back"), ("PgUp PgDn", "scroll the conversation")]),
            ("this row", [("n", "new session"), ("t", "new session with another agent (agy)"),
                          ("K", "end idle session"), ("N", "note"), ("M", "move to a machine"),
                          ("v", "conversation or screen")]),
            ("view", [("c", "all past sessions or the newest")]),
            ("this project", [("T", "send the folder and all its sessions to another machine"),
                              ("m", "mark or unmark for autorun"), ("r", "autorun now"), ("- +", "priority"),
                              ("space", "pause"), ("u", "unblock"), ("w", "answer a blocked project"), ("e", "edit"),
                              ("A", "account"), ("L", "last run")]),
            ("more", [("R", "refresh"), ("q", "close the hub")])]

    def __init__(self, key):
        super().__init__()
        self.key = key
        self.rows: list[dict] = []  # one per table line; group rules and notes have a "hdr:" key
        self.letters: dict = {}     # row letter -> table line
        self.previews: dict = {}
        self.steps: dict = {}  # session id -> first line of the run's last reply
        self.activity: dict = {}  # session id -> what the run and its subagents did last
        self.why = ""          # why the past sessions could not be read
        self.width_ = 0
        self.last_row = 0

    def compose(self) -> ComposeResult:
        yield Static(id="head")
        yield Table(id="sessions", show_header=False, cell_padding=0)
        yield Static(id="convrule")
        with VerticalScroll(id="preview"):
            yield Static(id="previewtext")
        yield Static(id="strip")
        yield HopBar()

    def on_mount(self):
        self.refresh_view()
        self.query_one(DataTable).focus()
        self.load()

    def on_screen_resume(self):
        self.refresh_view()

    def on_resize(self, ev):
        self.refresh_view()

    @property
    def sp(self):
        return self.app.mem["folders"].get(self.key)

    def current(self):
        return self.app.marked(self.sp) if self.sp else (None, None)

    @work(exclusive=True, group="sessions")
    async def load(self):
        """Fetch past sessions of this folder from its machine (parsed there, cached by mtime)."""
        sp = self.sp
        why = await self.app.fetch_past(self.key)
        self.why = f"past sessions on {host_of(sp['machine'])}: {why}" if why else ""
        self.refresh_view()

    def action_reload(self):
        self.app.action_refresh()
        self.load()

    def action_back(self):
        self.app.pop_screen()

    def action_cursor(self, d):
        """j/k: next or previous session, skipping the group rules."""
        t = self.query_one(DataTable)
        i = t.cursor_row + d
        while 0 <= i < len(self.rows) and self.is_hdr(i):
            i += d
        if 0 <= i < len(self.rows):
            t.move_cursor(row=i)

    def action_more(self):
        self.show_all = not self.show_all
        self.refresh_view()

    def on_key(self, ev):
        """A row's letter selects and opens it."""
        i = self.letters.get(ev.character)
        if i is None or self.app.asking or isinstance(self.app.focused, Input):
            return
        ev.stop()
        ev.prevent_default()
        self.query_one(DataTable).move_cursor(row=i)
        self.action_jump()

    def is_hdr(self, i):
        return self.rows[i]["key"].startswith("hdr:")

    def line(self, r, selected):
        """The two cells of a table line: the cursor bar and the row."""
        if "text" in r:
            return cursor_mark(False), r["text"]
        width = self.width_ - 1
        title_w = max(20, min(56, width * 45 // 100))
        desc_w = max(0, width - title_w - 14)
        dim = "past" in r
        glyph, color = r["glyph"]
        title = Text(r["title"].replace("\n", " "), FG_DARK if dim and not selected else
                     WHITE if selected else f"bold {FG}")
        title.truncate(title_w, overflow="ellipsis", pad=True)
        desc = Text(r["desc"].replace("\n", " "), FG if selected else DIM)
        desc.truncate(desc_w, overflow="ellipsis", pad=True)
        t = Text(" ", no_wrap=True).append(r["letter"] or " ", f"bold {AMBER}").append(" ").append(glyph, color)
        t.append(" ").append_text(title).append("  ").append_text(desc).append(f"{r['age']:>6} ", DIM)
        if selected:
            t.stylize(f"on {CURSOR_BG}")
        return cursor_mark(selected), t

    def mark_cursor(self):
        """Move the cursor bar and the grey background to the cursor row."""
        t = self.query_one(DataTable)
        for i, r in enumerate(self.rows[:t.row_count]):
            sel = i == t.cursor_row and not self.is_hdr(i)
            if sel != r.get("selected", False):
                r["selected"] = sel
                for c, cell in enumerate(self.line(r, sel)):
                    t.update_cell_at(Coordinate(i, c), cell)
        t._shown = [(self.line(r, r.get("selected", False)), {}) for r in self.rows]

    def refresh_view(self):
        sp = self.sp
        if not sp:
            return
        h, p = self.current()
        live = self.app.live.get(self.key)
        past = self.app.past.get(self.key)
        width = self.app.size.width
        head = Text("\n  ").append(sp["name"], f"bold {WHITE}")
        head.append(f"  {sp['machine'] or 'local'} · {short_path(sp['path'], 60)}", DIM)
        if p:
            head.append(f" · account {self.app.acc_label(str(p.get('account', 'auto')))}", DIM)
            summ = self.app.summ.get(h, {}).get(p["name"], {})
            head.append(f"        {tokens(summ.get('tokens_today'))} today", DIM)
        if not live:
            seen = max(filter(None, (sp.get("last_seen"), sp.get("last_activity"))), default=None)
            head.append(f"\n  no live terminals, last active {ago(seen)} ago", AMBER)
        if p and p.get("blocked"):
            head.append("\n  BLOCKED ", f"bold {RED}").append(p["blocked"], FG).append("   (w answers, u unblocks)", DIM)
        self.query_one("#head", Static).update(head.append("\n"))

        notes = self.app.mem["notes"]
        t = self.query_one(DataTable)
        keep = self.rows[t.cursor_row]["key"] if 0 <= t.cursor_row < len(self.rows) else None
        at = t.cursor_row
        agents = list((live or {}).get("agents", []))
        live_ids = {a["session_id"] for a in agents if a.get("session_id")}
        everywhere = self.app.live_sessions()  # a past session live in another folder's terminal is that live row
        for s in past or []:
            if s["id"] not in live_ids and s["id"] in everywhere:
                agents.append(everywhere[s["id"]])
                live_ids.add(s["id"])
        other = any(harness.get(x.get("harness")) is not harness.CLAUDE for x in [*agents, *(past or [])])
        main_acc = next((a["email"] for a in self.app.accounts()), None)  # named only when another one

        def row(key, glyph, title, desc, age, **data):
            return {"key": key, "glyph": glyph, "title": title, "desc": " · ".join(x for x in desc if x),
                    "age": age, "letter": "", **data}

        def note(key, text):
            return {"key": "hdr:" + key, "text": text}

        run = self.app.autorun_of(sp)
        if run and not run.get("session_id"):  # started by an older perchd: the newest session active since its start
            cands = [s for s in past or [] if s["id"] not in live_ids and s.get("harness", "claude") == "claude"
                     and _ts(s["last_activity"]) >= _ts(run.get("started"))]
            cands.sort(key=lambda s: (not (s.get("prompt") or "").startswith("You are running unattended"),
                                      -_ts(s["last_activity"])))
            run = {**run, "session_id": cands[0]["id"]} if cands else run
        alive = []
        for a in agents:
            hn = harness.get(a.get("harness"))
            state = {"waiting": "asks you"}.get(a["state"], a["state"])
            alive.append(row("live:" + a["target"], HOP_GLYPH[a["state"]], live_title(a, hn),
                             [hn.name if other else "", state, f"turn {a['turn']}" if a.get("turn") else "",
                              notes.get(a.get("session_id"))], "now", live=a))
        if run and run.get("session_id"):
            ps = next((s for s in past or [] if s["id"] == run["session_id"]), None)  # its transcript so far
            n = run.get("commits")
            alive.append(row("run:" + run["session_id"], HOP_GLYPH["working"],
                             f"autorun: {(ps or {}).get('title') or 'next roadmap item'}",
                             ["claude" if other else "", "working", f"{n} commit{'s' if n != 1 else ''}" if n else ""],
                             "now", run=run))
        older = []
        for s in past or []:
            if s["id"] in live_ids or run and s["id"] == run.get("session_id"):
                continue
            hn = harness.get(s.get("harness"))
            email = self.app.acc_email(host_of(sp["machine"]), s["account"]) if s.get("account") else None
            acc = self.acc_short(s.get("account")) if s.get("account") and (not email or email != main_acc) else ""
            used = " ".join(x for x in (tokens(s["tokens"]) if "tokens" in hn.caps else "", acc) if x)
            older.append(row("past:" + s["id"], (" ", DIM), s.get("title") or s["prompt"],
                             [hn.name if other else "", notes.get(s["id"]), used], short_ago(s["last_activity"]), past=s))

        rows = [note("live", rule("live", width - 1)), *alive] if alive else []
        if past is None:
            rows += [note("past", rule("past", width - 1)), note("loading", Text("     loading past sessions", DIM))]
        elif older:
            shown = older if self.show_all else older[:self.PAST_SHOWN]
            rows += [note("past", rule("past", width - 1)), *shown]
            if len(older) > self.PAST_SHOWN:
                rows.append(note("more", Text(f"     {len(older) - len(shown)} more · c shows them" if not self.show_all
                                              else "     c shows the newest only", DIM)))
        elif not alive:
            rows.append(note("empty", Text("     no sessions yet: n starts one", DIM)))
        if self.why:
            rows.append(note("why", Text(f"     {self.why}", AMBER)))

        sessions = [i for i, r in enumerate(rows) if not r["key"].startswith("hdr:")]
        self.letters = dict(zip(self.LETTERS, sessions))
        for letter, i in self.letters.items():
            rows[i]["letter"] = letter
        self.rows = rows
        keys = [r["key"] for r in rows]
        target = keys.index(keep) if keep in keys and not keep.startswith("hdr:") else \
            min(sessions, key=lambda i: abs(i - at), default=0)
        if rows and sessions:
            rows[target]["selected"] = True
        if self.width_ != width - 1:
            self.width_ = width - 1
            t.clear(columns=True)
            t.add_column("", key="mark", width=1)
            t.add_column("", key="row", width=self.width_ - 1)
        t.clear()
        for r in rows:
            t.add_row(*self.line(r, r.get("selected", False)))
        t.commit()
        t.move_cursor(row=target)
        self.render_strip(h, p)
        if run and run.get("session_id"):
            self.fetch_step(run["session_id"])
        if run and run.get("session_id"):
            rh, rp = self.app.known(sp)
            if rp:
                self.fetch_activity(rh, rp["name"], run["session_id"])
        self.show_preview()
        self.query_one(HopBar).sync()

    @work(exclusive=True, group="step")
    async def fetch_step(self, sid):
        """What the run is doing, for the autorun section: the first line of its last reply."""
        res, _ = await self.app.conversation(self.sp["machine"], sid)
        if res and self.keep_step(sid, res):
            self.render_strip(*self.current())

    @work(exclusive=True, group="activity")
    async def fetch_activity(self, h, name, sid):
        """The run's subagents and last tool call, from `show` on its machine (an older perchd sends none)."""
        ok, out = await self.app.call(h, "show", name, "--json")
        try:
            act = (json.loads(out)["running"] or {}).get("activity") or {} if ok else None
        except (ValueError, KeyError, TypeError, AttributeError):
            act = None
        if act is not None and act != self.activity.get(sid):
            self.activity[sid] = act
            self.render_strip(*self.current())

    def keep_step(self, sid, res):
        last = next((x["t"] for x in reversed(res["items"]) if x["k"] not in ("user", "tools") and x["t"].strip()), "")
        self.steps[sid] = last.strip().split("\n")[0]
        return bool(self.steps[sid])

    def render_strip(self, h, p):
        """The autorun section: state, then (while a run goes) its limits and current step, else the last run."""
        width = self.app.size.width - 1
        run = self.app.autorun_of(self.sp)
        if not p:
            old = self.app.known(self.sp)[1]  # unmarked: `r` still runs it, and that run shows here
            if not (old and run):
                t = rule("autorun", width).append("\n  off for this project · m marks it for autorun", DIM)
                if old:
                    t.append(" · r runs it once", DIM)
                return self.query_one("#strip", Static).update(t)
            p = old
        side = f"prio {p['priority']}"
        if p["total"]:
            side = f"roadmap {p['done']}/{p['total']} · {side}"
        t = rule("autorun", width, side).append("\n  ")
        if run:  # a run started by hand goes on while the project is unmarked
            t.append("● ", GREEN).append(f"running {ago(run.get('started')).replace(' ', '')}", FG)
            if "manual" in run:
                t.append(" · ", DIM).append("by hand" if run["manual"] else "scheduled", DIM)
            lim = {k: v for k, v in (run.get("limits") or {}).items() if k != "manual"}
            if lim:
                t.append(" · ", DIM).append_text(limits_text(lim))
            step = self.steps.get(run.get("session_id"))
            if step:
                t.append("\n  now: " + step, DIM)
            for line in activity_lines(self.activity.get(run.get("session_id")) or {}, width - 3):
                t.append("\n  ").append_text(line)
            return self.query_one("#strip", Static).update(t)
        else:
            t.append_text(state_text(p["state"]))
            if p.get("sync"):
                t.append(" · ", DIM).append(p["sync"], AMBER)
            d = self.app.data[h]["status"].get("decision", {})
            t.append(" · next: ", DIM).append(d.get("reason", "-") if d.get("project") in (None, p["name"]) else
                                             f"{d.get('project')} first", DIM)
        lr = p.get("last_run")
        if lr:
            why = core.end_reason(lr)
            t.append("\n  last run ", DIM).append(f"{ago(lr['end'])} ago: ", DIM)
            t.append(why, TEAL if why == "finished" else AMBER)
            if (lr.get("summary") or "").strip():
                t.append(" · ", DIM).append(lr["summary"].replace("\n", " "), DIM)
        self.query_one("#strip", Static).update(t)

    def selected(self):
        t = self.query_one(DataTable)
        i = t.cursor_row
        return self.rows[i] if 0 <= i < len(self.rows) and not self.is_hdr(i) else None

    def on_data_table_row_highlighted(self, ev):
        i = self.query_one(DataTable).cursor_row  # not the event's: a redraw passes through row 0
        if 0 <= i < len(self.rows) and self.is_hdr(i):  # a click or Home/End on a rule: the next session
            ahead = [j for j in range(len(self.rows)) if not self.is_hdr(j)]
            if ahead:
                down = i > self.last_row
                pick = next((j for j in (ahead if down else ahead[::-1]) if (j > i) == down), ahead[0 if not down else -1])
                return self.query_one(DataTable).move_cursor(row=pick)
        self.last_row = i
        self.mark_cursor()
        self.show_preview()
        self.query_one(HopBar).sync()

    def conv_rule(self, name, right=""):
        self.query_one("#convrule", Static).update(rule(name, self.app.size.width - 1, right))

    def show_preview(self):
        r = self.selected()
        box = self.query_one("#previewtext", Static)
        pv = self.query_one("#preview")
        if not r:
            self.conv_rule("conversation")
            return box.update(Text("select a session", DIM))
        raw = "live" in r and (self.raw or not self.has_conversation(r))
        if "past" in r and "transcript" not in row_harness(r).caps:  # no transcript to read: what the row knows
            self.conv_rule("your prompts", f"{row_harness(r).label} session {r['past']['id'][:8]}")
            return box.update(prompts_text(r["past"]))
        key = (r["key"], raw)
        if key in self.previews:
            box.update(self.previews[key])
            self.call_after_refresh(pv.scroll_end, animate=False)
        else:
            box.update(Text("loading...", DIM))
        if "run" in r:
            self.conv_rule("conversation", f"autorun {r['run']['session_id'][:8]} · refreshes with the hub")
        elif "live" in r:
            self.conv_rule("screen" if raw else "conversation",
                           f"v {'conversation' if raw else 'screen'}" if self.has_conversation(r) else "")
        else:
            self.conv_rule("conversation", f"{r['past']['id'][:8]} · {tokens(r['past']['tokens'])} tokens, "
                           f"{tokens(r['past']['cache_read'])} cache reads, {r['past']['messages']} replies")
        self.fetch_preview(r, raw)

    def has_conversation(self, r):
        """A live row whose transcript the hub can read (a Claude Code session with a known id)."""
        return bool(r["live"].get("session_id")) and "transcript" in row_harness(r).caps

    def action_raw(self):
        r = self.selected()
        if r and "live" in r and self.has_conversation(r):
            self.raw = not self.raw
            self.show_preview()
            self.query_one(HopBar).sync()

    def action_page(self, d):
        pv = self.query_one("#preview")
        pv.scroll_page_down(animate=False) if d > 0 else pv.scroll_page_up(animate=False)

    @work(exclusive=True, group="preview")
    async def fetch_preview(self, r, raw):
        await asyncio.sleep(0.15)  # debounce cursor movement
        try:
            if raw:
                text = await self.app.backend.read(r["live"]["target"], 20)
                out = Text(text.rstrip() or "(empty)")
            else:
                ref = r["live"]["session_id"] if "live" in r else r["run"]["session_id"] if "run" in r else r["past"]["file"]
                res, err = await self.app.conversation(self.sp["machine"], ref)
                if not res and "live" in r and "not found" in err:  # a new session writes its transcript later
                    text = await self.app.backend.read(r["live"]["target"], 20)
                    out = Text(text.rstrip() or "(empty)")
                elif res and "run" in r and self.keep_step(r["run"]["session_id"], res):
                    self.render_strip(*self.current())
                if res or "live" not in r or "not found" not in err:
                    out = (conv_text(res["items"], plain) if res else
                           Text("no output yet", DIM) if "run" in r and "not found" in err else Text(err[-300:], RED))
        except hc.BackendError as e:
            out = Text(str(e), RED)
        self.previews[(r["key"], raw)] = out
        if self.selected() is r:
            self.query_one("#previewtext", Static).update(out)
            self.call_after_refresh(self.query_one("#preview").scroll_end, animate=False)

    def acc_short(self, number):
        """Account column of a past session: its alias or email initial part (cswap numbers differ per machine)."""
        e = self.app.acc_email(host_of(self.sp["machine"]), number) if number else None
        return (self.app.acc_label(e) if e else f"#{number}" if number else "-")[:4]

    def command(self, resume=None):
        return self.app.session_argv(self.key, resume)

    def check_action(self, action, parameters):
        """Enter in an inline prompt submits the prompt, it does not open the row."""
        return not (action in ("open", "jump") and isinstance(getattr(self.app.focused, "parent", None), InlinePrompt))

    def action_jump(self):
        r = self.selected()
        if r and "run" in r:  # resuming a running session would fork it
            return self.app.notify("this autorun run is still going")
        if r and "live" in r:
            self.app.jump(self.key, r["live"])
        elif r:
            self.app.resume(self.key, r["past"])

    def action_new(self):
        self.app.jump(self.key, None, self.command())

    def action_new_other(self):
        """t: pick a coding agent other than Claude Code and start it in this folder."""
        hs = [h for h in self.app.harnesses_on(self.sp) if h.name != "claude"]
        if not hs:
            h = host_of(self.sp["machine"])
            return self.app.notify(f"no other agent on {h} (agy not installed there, or perchd there too old: "
                                   f"perchd deploy {h})", severity="warning")

        def picked(name):
            if name:
                self.app.jump(self.key, None, self.app.session_argv(self.key, None, name))
        if len(hs) == 1:
            return picked(hs[0].name)
        self.app.push_screen(HarnessPicker(hs), picked)

    def action_kill(self):
        r = self.selected()
        if not r or "live" not in r:
            return self.app.notify("K ends a live idle session; select one")
        a = r["live"]
        if a["state"] == "working":
            return self.app.notify(f"{a['target']} is working; wait until it is idle", severity="warning")

        self.app.ask(f"kill {a['target']} ({self.sp['name']})?", lambda: self.app.kill(a["target"]))

    def action_note(self):
        r = self.selected()
        if r and "run" not in r:
            sid = r["live"].get("session_id") if "live" in r else r["past"]["id"]
            self.app.edit_note(sid, self.refresh_view)

    def action_handoff(self):
        """T: send this project (folder and sessions) to another machine."""
        self.app.handoff(self.key)

    def action_move(self):
        """M: move the selected session to another project folder, on this or another machine."""
        r = self.selected()
        if r and "run" in r:
            return self.app.notify("this autorun run is still going", severity="warning")
        if r and "move" not in row_harness(r).caps:
            return self.app.notify(f"only Claude Code sessions move; this is {row_harness(r).label}", severity="warning")
        if r:
            self.app.move_flow(self.key, r.get("live"), r.get("past"))


class AnswerScreen(ModalScreen):
    """A text field under a text that may be long (it scrolls above the field). Enter returns the text, Esc None."""

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, title, shown, placeholder=""):
        super().__init__()
        self.title_text, self.shown, self.placeholder = title, shown, placeholder

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog", id="inputbox"):
            with VerticalScroll(id="inputtext"):
                yield Static(Text(self.shown, FG))
            yield Input(placeholder=self.placeholder, id="inputfield")

    def on_mount(self):
        self.query_one("#inputbox").border_title = self.title_text
        self.query_one("#inputbox").border_subtitle = "Enter sends, Esc cancels"
        self.query_one(Input).focus()

    def on_input_submitted(self, ev: Input.Submitted):
        self.dismiss(ev.value)

    def action_cancel(self):
        self.dismiss(None)


class FolderPicker(ModalScreen):
    """Pick a project folder (filter as you type), or type a path starting with / or ~."""

    BINDINGS = [Binding("escape", "cancel", show=False), Binding("down", "down", show=False),
                Binding("up", "up", show=False),
                # letters type into the field; they navigate only when the list has focus (Tab)
                Binding("j", "down", show=False), Binding("k", "up", show=False),
                Binding("l,right", "pick", show=False), Binding("h,left", "cancel", show=False)]

    def __init__(self, folders, machine):
        super().__init__()
        self.folders = sorted(folders, key=lambda f: ((f["machine"] or "") != (machine or ""), f["name"].lower()))
        self.machine = machine

    def compose(self) -> ComposeResult:
        from textual.containers import Vertical
        from textual.widgets import OptionList
        with Vertical(classes="dialog", id="picker"):
            yield Static(Text("type to filter (name, path or machine), or a path (/... or ~/..., "
                              "machine:/... for another machine); ↑↓ choose, Enter moves; Tab to the list for j k l h",
                              DIM))
            yield Input(placeholder="folder", id="pick")
            yield OptionList(id="choices")

    def on_mount(self):
        self.query_one("#picker").border_title = f"Move session (from {self.machine or 'local'}) to"
        self.fill("")
        self.query_one(Input).focus()

    def fill(self, q):
        from textual.widgets import OptionList
        ol = self.query_one(OptionList)
        ol.clear_options()
        q = q.lower()
        self.shown = [f for f in self.folders if fuzzy(q, f["name"], f["path"], f["machine"] or "local")]
        for f in self.shown:
            ol.add_option(Text(f["name"], f"bold {FG}").append(f"  {f['machine'] or 'local'}", CYAN)
                          .append(f"  {short_path(f['path'], 60)}", DIM))
        if self.shown:
            ol.highlighted = 0

    def on_input_changed(self, ev: Input.Changed):
        self.fill(ev.value.strip())

    def action_down(self):
        from textual.widgets import OptionList
        self.query_one(OptionList).action_cursor_down()

    def action_up(self):
        from textual.widgets import OptionList
        self.query_one(OptionList).action_cursor_up()

    def on_input_submitted(self, ev: Input.Submitted):
        from textual.widgets import OptionList
        v = ev.value.strip()
        m, _, path = v.partition(":") if ":" in v and not v.startswith(("/", "~")) else (None, "", v)
        if path.startswith(("/", "~")):
            m = None if m in (None, "", "local") else m
            self.dismiss({"machine": m if m is not None else self.machine, "path": path.rstrip("/") or "/"})
            return
        i = self.query_one(OptionList).highlighted
        if self.shown and i is not None:
            self.dismiss(self.shown[i])

    def action_pick(self):
        from textual.widgets import OptionList
        i = self.query_one(OptionList).highlighted
        if self.shown and i is not None:
            self.dismiss(self.shown[i])

    def on_option_list_option_selected(self, ev):
        self.dismiss(self.shown[ev.option_index])

    def action_cancel(self):
        self.dismiss(None)


class HarnessPicker(ModalScreen):
    """Pick a coding agent for a new session. Enter or l starts it, Esc cancels."""

    BINDINGS = [Binding("escape", "cancel", show=False), Binding("h,left", "cancel", show=False),
                Binding("j", "down", show=False), Binding("k", "up", show=False), Binding("l,right", "pick", show=False)]

    def __init__(self, hs):
        super().__init__()
        self.hs = hs

    def compose(self) -> ComposeResult:
        from textual.widgets import OptionList
        with Vertical(classes="dialog", id="picker"):
            yield OptionList(*(Text(h.label, f"bold {FG}").append(f"  {h.name}", DIM) for h in self.hs), id="choices")

    def on_mount(self):
        from textual.widgets import OptionList
        self.query_one("#picker").border_title = "New session with"
        ol = self.query_one(OptionList)
        ol.highlighted = 0
        ol.focus()

    def action_down(self):
        from textual.widgets import OptionList
        self.query_one(OptionList).action_cursor_down()

    def action_up(self):
        from textual.widgets import OptionList
        self.query_one(OptionList).action_cursor_up()

    def action_pick(self):
        from textual.widgets import OptionList
        i = self.query_one(OptionList).highlighted
        if i is not None:
            self.dismiss(self.hs[i].name)

    def on_option_list_option_selected(self, ev):
        self.dismiss(self.hs[ev.option_index].name)

    def action_cancel(self):
        self.dismiss(None)


class HandoffScreen(Screen):
    """T: send a project to another machine. Plain text in four steps: pick the machine, read the plan,
    watch it copy, then open the newest session there. Keys: a letter picks, ⏎ goes on, esc goes back."""

    DEFAULT_CSS = """
    HandoffScreen { background: $tn-bg; }
    HandoffScreen #hbody { height: 1fr; padding: 1 2; background: $tn-bg; }
    HandoffScreen #hfoot { dock: bottom; height: 1; padding: 0 1; background: $tn-bg-dark; }
    """

    def __init__(self, key):
        super().__init__()
        self.key, self.phase, self.dst, self.plan, self.lines, self.result = key, "pick", None, None, [], None
        self.hosts = {}  # target host -> its project-info (None while unknown or offline)
        self.letters = {}

    def compose(self) -> ComposeResult:
        yield Static(id="hbody")
        yield Static(id="hfoot")

    def on_mount(self):
        f = self.app.mem["folders"][self.key]
        self.pname, self.src = f["name"], host_of(f["machine"])
        used = {"q"}
        for h in (x for x in self.app.hosts if x != self.src):
            c = next((c for c in h.lower() + "0123456789" if c.isalnum() and c not in used), None)
            used.add(c)
            self.letters[c] = h
            self.hosts[h] = None
        self.draw()
        self.app.run_worker(self.probe_all(), group="handoff-probe")

    async def probe_all(self):
        for h in list(self.hosts):
            if h in self.app.online():
                self.hosts[h] = await self.app.handoff_target_info(self.key, h)
                if self.phase == "pick":
                    self.draw()

    def draw(self):
        t, foot = Text(), Text()
        key = lambda k, l: foot.append(k, BLUE).append(" " + l, DIM).append("  ")
        if self.phase == "pick":
            t.append(f"send {self.pname} to\n\n", f"bold {FG}")
            for c, h in self.letters.items():
                on = h in self.app.online()
                t.append(f"  {c}  ", AMBER).append(f"{h:<14}", FG).append("online" if on else "offline", DIM if on else RED)
                if (self.hosts.get(h) or {}).get("exists") and not (self.hosts[h] or {}).get("empty"):
                    t.append("  has an older copy", DIM)
                t.append("\n")
            key("letter", "pick"), key("esc", "back")
        elif self.phase == "plan":
            p = self.plan
            if not p:
                t.append(f"send {self.pname} to {self.dst}\n\nlooking at both folders...", DIM)
            else:
                t.append(f"send {self.pname} to {self.dst}\n\n", f"bold {FG}")
                t.append(f"  folder    {short_path(p['path'], 60)}  {fmt_bytes(p['size'])}\n", FG)
                t.append("            " + (f"new on {self.dst}" if p["new"] else
                                           f"older copy there ({p['behind']} commit{'s' if p['behind'] != 1 else ''} behind)"
                                           if p["git"] else "a folder with files is there") + "\n", DIM)
                t.append(f"  sessions  {len(p['sessions'])}", FG)
                if p["live"]:
                    t.append(f", {p['live']} live", FG)
                    t.append(f" (keeps running here, {self.dst} gets it as of now)", DIM)
                t.append("\n  left out  ", FG).append(".venv, node_modules, caches, .env*, *.pem, *.key"
                                                      + (", .handoff-exclude" if p["custom"] else ""), DIM)
                t.append("\n")
                for ln in p["stop"]:
                    t.append("\n  " + ln, RED if ln is p["stop"][0] else DIM)
                if p["stop"]:
                    t.append("\n")
                    key("esc", "back")
                else:
                    key("⏎", "send"), key("esc", "back")
        elif self.phase == "run":
            t.append(f"sending {self.pname} to {self.dst}\n\n", f"bold {FG}")
            for ln, done in self.lines:
                t.append("  " + ("✓ " if done else "● "), TEAL if done else AMBER).append(ln + "\n", FG)
            key("esc", "let it run in the background")
        else:
            r = self.result
            t.append(f"{self.pname} is on {self.dst}\n\n", f"bold {FG}")
            for ln, _ in self.lines:
                t.append("  ✓ ", TEAL).append(ln + "\n", FG)
            if r["pyproject"]:
                t.append(f"\n  run uv sync there for .venv\n", DIM)
            if r["resume"]:
                key("⏎", "open the newest session there")
            key("esc", "done")
        self.query_one("#hbody", Static).update(t)
        self.query_one("#hfoot", Static).update(foot)

    def progress(self, lines):
        self.lines = lines
        if self.is_attached and self.phase == "run":
            self.draw()

    def on_key(self, ev):
        k = ev.key
        if self.phase == "pick" and k in self.letters:
            ev.stop()
            h = self.letters[k]
            if h not in self.app.online():
                return self.app.notify(f"{h} is offline", severity="warning")
            self.dst, self.plan, self.phase = h, None, "plan"
            self.draw()
            self.app.run_worker(self.make_plan(h), group="handoff-plan", exclusive=True)
        elif k == "escape":
            ev.stop()
            if self.phase == "plan":
                self.phase = "pick"
                self.draw()
            else:
                self.app.pop_screen()
        elif k == "enter":
            ev.stop()
            if self.phase == "plan" and self.plan and not self.plan["stop"]:
                self.phase, self.lines = "run", [("packing the folder", False)]
                self.draw()
                self.app.run_worker(self.send(), group="handoff-send")
            elif self.phase == "done" and self.result["resume"]:
                self.app.pop_screen()
                self.app.resume(self.result["key"], {"id": self.result["resume"], "profile_account": None})

    async def make_plan(self, h):
        plan = await self.app.handoff_plan(self.key, h)
        if self.phase == "plan" and self.dst == h:
            self.plan = plan
            self.draw()

    async def send(self):
        res = await self.app.handoff_send(self.plan, self.progress)
        if not res:  # the error is already a notification
            return self.app.pop_screen() if self.is_attached else None
        self.result, self.phase = res, "done"
        if self.is_attached:
            self.draw()
        else:
            self.app.notify(f"{self.pname} is on {self.dst} (T on its row there, or l: sessions)", timeout=8)


# ---------------------------------------------------------------- app
class AutorunApp(App):
    """The perchd hub."""

    TITLE = "perchd"
    ENABLE_COMMAND_PALETTE = False
    SSH_OPTS = ["-o", "ControlMaster=auto", "-o", "ControlPath=~/.ssh/cm-perchd-%r@%h:%p",
                "-o", "ControlPersist=10m", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
    BINDINGS = [Binding("y", "answer(True)", show=False, priority=True),
                Binding("n", "answer(False)", show=False, priority=True),
                Binding("escape", "answer(None)", show=False, priority=True),
                Binding("q", "close", show=False, priority=True), Binding("backspace", "back", show=False),
                Binding("question_mark", "help", show=False)]
    asking = None  # (question, on_yes) while an inline y/n prompt shows in the key bar
    CSS = """
    /* Tokyo Night: palette in theme.py, as $tn-* variables. Explicit backgrounds everywhere,
       so nothing shows through in an hc-tui popup. */
    Screen { background: $tn-bg; color: $tn-fg; }
    ModalScreen { background: $tn-bg-dark 60%; }
    .top { height: 1; background: $tn-bg-dark; }
    #overview { height: auto; max-height: 7; background: $tn-bg; margin: 1 0; }
    #projbox { height: 1fr; border: round $tn-border; background: $tn-bg;
        border-title-color: $tn-blue; border-subtitle-color: $tn-comment; }
    #projbox DataTable, #projbox DataTable:focus { border: none; scrollbar-size-horizontal: 0; }
    #inbox-sum { height: 2; background: $tn-bg; border-bottom: solid $tn-border; padding: 0 1; }
    #proj-sum { height: 1; background: $tn-bg; padding: 0 1; }
    DataTable { background: $tn-bg; border: round $tn-border; height: 1fr; scrollbar-size-vertical: 1;
        border-title-color: $tn-blue; border-subtitle-color: $tn-comment; }
    DataTable:focus { border: round $tn-border; background-tint: $tn-bg 0%; }
    DataTable:focus > .datatable--header { background-tint: $tn-bg 0%; }
    DataTable > .datatable--header-cursor { background: $tn-selection; }
    DataTable > .datatable--header-hover { background: $tn-bg; }
    DataTable > .datatable--header { background: $tn-bg; color: $tn-comment; text-style: none; }
    DataTable > .datatable--cursor { background: $tn-selection; color: $tn-fg; text-style: none; }
    DataTable:focus > .datatable--cursor { background: $tn-selection; }
    DataTable > .datatable--hover { background: $tn-bg; }
    DataTable > .datatable--header-hover { background: $tn-bg; }
    DataTable > .datatable--fixed { background: $tn-bg; }
    #head { height: auto; background: $tn-bg; }
    #sessions, #sessions:focus { height: auto; max-height: 40%; border: none; scrollbar-size-horizontal: 0; }
    #sessions > .datatable--cursor, #sessions:focus > .datatable--cursor { background: $tn-bg; }
    #convrule { height: 2; padding-top: 1; background: $tn-bg; }
    #preview { height: 1fr; padding: 0 2; background: $tn-bg; scrollbar-size-vertical: 1; }
    #strip { height: auto; max-height: 12; padding-top: 1; background: $tn-bg; text-wrap: nowrap;
        text-overflow: ellipsis; margin-bottom: 1; }
    #hint { height: 1; }
    LogScreen, InputScreen, AnswerScreen, PickHostScreen, FolderPicker { align: center middle; }
    #picker { width: 90; height: 24; }
    #inputbox { width: 90; max-width: 100%; max-height: 90%; }
    #inputtext { height: auto; max-height: 12; background: $tn-bg; margin-bottom: 1; scrollbar-size-vertical: 1; }
    #choices { height: 1fr; background: $tn-bg; border: none; }
    #logbox { width: 90%; height: 85%; border: round $tn-border; background: $tn-bg; padding: 0 1;
        border-title-color: $tn-blue; }
    #hostpick { width: 40; }
    #hostlist { height: auto; max-height: 12; background: $tn-bg; border: none; }
    .dialog { width: 64; height: auto; border: round $tn-border; background: $tn-bg; padding: 1 2;
        border-title-color: $tn-blue; }
    .dialog .msg { margin-bottom: 1; }
    Input { background: $tn-bg-highlight; border: tall $tn-bg-highlight; color: $tn-fg; }
    Input:focus { border: tall $tn-blue; }
    InlinePrompt Input, InlinePrompt Input:focus { border: none; height: 1; padding: 0 1; background: $tn-bg-highlight; }
    #projbox FilterLine { padding: 0 1; }
    InboxScreen FilterLine { padding: 0 2; }
    #filter, #filter:focus { width: auto; height: 1; border: none; padding: 0; color: $tn-fg;
        background: transparent; background-tint: $tn-bg 0%; }
    Toast { background: $tn-bg-highlight; color: $tn-fg; padding: 0 1; }
    Toast.-information { border-left: outer $tn-blue; }
    Toast.-warning { border-left: outer $tn-yellow; }
    Toast.-error { border-left: outer $tn-red; }
    Toast .toast--title { color: $tn-fg-dark; }
    #budgethead { height: 3; padding: 1 0 0 0; background: $tn-bg; }
    #budgets { height: 1fr; background: $tn-bg; scrollbar-size-vertical: 1; }
    BudgetPanel { height: auto; margin-bottom: 1; background: $tn-bg; }
    """

    HIDDEN_REFRESH = 120  # s between background refreshes while the resident hub is hidden

    def __init__(self, popup=False, client=None, resident=False, window=False, park=False):
        super().__init__()
        self.register_theme(THEME)
        self.theme = THEME.name
        self.window = window  # --window: resident in its own foot window, hidden in Hyprland's special:perchd
        self.park = park      # --window --park: hide the window as soon as it is found (perchd start)
        self.win = None       # window.Window once the server runs
        self.resident = resident or window
        self.popup = popup or self.resident
        self.hidden = False   # resident hub: its peek is closed / its window is parked
        self.last_refresh = 0.0
        self.src_stamp = source_stamp()
        cfg = load_hosts()
        self.hosts, self.remote_cmd = cfg["hosts"], cfg["remote_cmd"]
        self.client_override = client  # --client: beats hosts.toml `client`
        self.backend = hc.HcBackend(cfg["hc_cmd"], cfg["herdr_app_cmd"], client or cfg["client"])
        self.backend.defer_focus = popup and not self.resident  # a separate window needs no deferral
        self.view_settings(cfg)
        self.data = {h: {"status": None, "ok": None, "error": None} for h in self.hosts}
        self.summ: dict = {}      # host -> {project: {tokens_today, last_activity, sessions}}
        self.live: dict = {}      # folder key -> live folder (from hc)
        self.spaces: set = set()  # (machine, raw space) with live terminals
        self.past: dict = {}      # folder key -> [past sessions]
        self.inbox: dict = {}     # host -> {folders: [inbox paths there], sessions: [...]} (`perchd inbox`)
        self.roots: dict = {}     # (machine or "", path) -> git root on that machine
        self.want_roots: set = set()  # (machine, path) of remote paths not resolved yet
        self.roots_retry: dict = {}   # machine -> time before which a failed `perchd roots` is not retried
        self.old_perchd: dict = {}    # host -> time before which its perchd is taken as too old for --harness
        self.live_ids: dict = {}      # host -> `perchd live-ids` map, None for a perchd without it
        self.no_live_ids: dict = {}   # host -> time before which its perchd is taken as too old for live-ids
        self.snap: dict = {}
        self.pending: dict = {}
        self.updated = None
        self.mem = self.load_mem()

    # ------------------------------------------------------------ remembered folders and notes
    RECENT_DAYS = 14

    @staticmethod
    def load_mem():
        """hub.json: {folders: {key: {key, machine, path, name, last_seen, last_activity, last_space, forgotten}}, notes}.

        Entries of the older space-keyed format (`spaces`) become folder
        entries (git root of their path on this machine); notes are kept.
        """
        try:
            m = json.loads(core.state("hub.json").read_text())
        except (OSError, ValueError):
            m = {}
        folders = m.get("folders", {})
        for sp in sorted(m.get("spaces", {}).values(), key=lambda x: x.get("last_seen") or ""):
            path = sp.get("path") or ""
            if not path:
                continue
            root = sessions.git_root(path) if not sp.get("machine") and os.path.isdir(path) else path
            key = hc.folder_key(sp.get("machine"), root)
            folders[key] = {**folders.get(key, {}), "key": key, "machine": sp.get("machine"), "path": root,
                            "name": folder_name(root), "last_seen": sp.get("last_seen"), "last_space": sp.get("space")}
        return {"folders": folders, "notes": m.get("notes", {}), "done": m.get("done", {}), "migrated": "spaces" in m}

    def save_mem(self):
        p = core.state("hub.json")
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"folders": self.mem["folders"], "notes": self.mem["notes"],
                                   "done": self.mem["done"]}, indent=1))
        tmp.replace(p)

    def root_of(self, machine, cwd):
        """Project folder of a cwd: its git root on its own machine (cached per machine and path).

        A remote path not resolved yet is returned as it is and queued for
        `resolve_roots` (one `perchd roots` call per machine).
        """
        k = (machine or "", cwd)
        if k not in self.roots:
            if machine:
                self.want_roots.add((machine, cwd))
                return cwd
            self.roots[k] = sessions.git_root(cwd) if os.path.isdir(cwd) else cwd
        return self.roots[k]

    async def resolve_roots(self):
        """Ask each machine for the git roots of its queued paths (`perchd roots --json`, batched)."""
        by = {}
        for m, p in self.want_roots:
            if (host_of(m) in self.hosts and self.data[host_of(m)]["ok"] is not False
                    and self.roots_retry.get(m, 0) < time.time()):
                by.setdefault(m, set()).add(p)
        self.want_roots = set()

        async def one(m, paths):
            ok, out = await self.call(host_of(m), "roots", "--json", *sorted(paths), timeout=20)
            try:
                res = json.loads(out) if ok else {}
            except ValueError:
                res = {}
            if not ok:  # an older perchd there: paths stay as they are; try again in 5 minutes
                self.roots_retry[m] = time.time() + 300
            for p, r in res.items():
                self.roots[(m, p)] = r
        await asyncio.gather(*(one(m, ps) for m, ps in by.items()))
        return bool(by)

    def rekey_mem(self):
        """Merge remembered folders that are not a git root on their machine into their root (once resolved)."""
        fs, changed = self.mem["folders"], False
        for key, f in list(fs.items()):
            root = self.root_of(f.get("machine"), f["path"])
            if root == f["path"]:
                continue
            fs.pop(key)
            dest = self.entry(f.get("machine"), root)
            for k in ("last_seen", "last_activity"):
                v = max(filter(None, (dest.get(k), f.get(k))), default=None, key=_ts)
                if v:
                    dest[k] = v
            if not dest.get("last_space") and f.get("last_space"):
                dest["last_space"] = f["last_space"]
            changed = True
        if changed:
            self.save_mem()

    def live_sessions(self):
        """{claude session id: live agent} over every machine."""
        return {a["session_id"]: a for lf in self.live.values() for a in lf.get("agents") or [] if a.get("session_id")}

    def entry(self, machine, path):
        return hubfolders.entry(self.mem["folders"], machine, path)

    def remember(self, folders):
        """Record every live folder (last seen now, the space most of its terminals are in)."""
        now = now_iso()
        for lf in folders:
            f = self.entry(lf["machine"], lf["path"])
            f.update(last_seen=now, forgotten=None)
            if lf["spaces"]:
                f["last_space"] = max(lf["spaces"], key=lf["spaces"].get)
        self.save_mem()

    def remember_recent(self, host, rows):
        """Record folders with recent interactive Claude sessions on a host (from `perchd sessions --recent`)."""
        machine = None if host == "local" else host
        for r in rows:
            f = self.entry(machine, r["path"])
            f["last_activity"] = r["last_activity"]
            if r.get("harnesses"):
                f["harnesses"] = r["harnesses"]
        self.save_mem()

    def harnesses_in(self, sp):
        """The harnesses with live or recent sessions in a folder, in registry order; Claude Code when none is known."""
        lf = self.live.get(sp["key"]) or {}
        names = {a.get("harness") or "claude" for a in lf.get("agents") or []} | set(sp.get("harnesses") or [])
        return [h for h in harness.HARNESSES.values() if h.name in (names or {"claude"})]

    def harness_tags(self, sp):
        """Names and labels of the agents with sessions in a folder (live or recent), but Claude Code's, for the filter."""
        lf = self.live.get(sp["key"]) or {}
        names = {a.get("harness") for a in lf.get("agents") or []} | set(sp.get("harnesses") or [])
        hs = [harness.get(n) for n in names if n and n != "claude"]
        return [x for h in hs for x in (h.name, h.label)]

    def harnesses_on(self, sp):
        """Harnesses that can start in folder `sp` on its machine: on there and their command found
        (from its `perchd status`); Claude Code alone for a perchd too old to say."""
        st = (self.data.get(host_of((sp or {}).get("machine"))) or {}).get("status") or {}
        info = st.get("harnesses") or {}
        return [harness.CLAUDE] + [h for n, h in harness.HARNESSES.items()
                                   if n != "claude" and (info.get(n) or {}).get("enabled") and info[n].get("found")]

    def inbox_dirs(self, machine):
        h = host_of(machine)
        if h in self.inbox:
            return self.inbox[h]["folders"]
        return [os.path.expanduser(x) for x in core.DEFAULTS["inbox"]] if not machine else []

    def in_inbox(self, f):
        """True for a folder at or below an inbox folder of its machine (its sessions are inbox rows)."""
        p = f["path"]
        return any(p == i or p.startswith(i.rstrip("/") + "/") for i in self.inbox_dirs(f.get("machine")))

    def inbox_rows(self):
        """One row per inbox session on every machine (past from `perchd inbox`, plus live ones not listed yet)."""
        out, seen, notes = [], set(), self.mem["notes"]
        live_by = self.live_sessions()
        for h, ib in self.inbox.items():
            m = None if h == "local" else h
            for s in ib.get("sessions", []):
                lv = live_by.get(s["id"])
                fk = self.entry(m, s["inbox"])["key"]
                out.append({"key": f"inbox:{h}:{s['id']}", "host": h, "machine": m, "sid": s["id"], "s": s, "live": lv,
                            "inbox": s["inbox"], "folder_key": fk, "title": s.get("title"), "prompt": s.get("prompt"),
                            "note": notes.get(s["id"]), "seen": s["last_activity"], "suggest": s.get("suggest")})
                seen.add((h, s["id"]))
        for key, lf in self.live.items():
            if not self.in_inbox(lf):
                continue
            h = host_of(lf["machine"])
            ibp = next((i for i in self.inbox_dirs(lf["machine"])
                        if lf["path"] == i or lf["path"].startswith(i.rstrip("/") + "/")), lf["path"])
            for a in lf["agents"]:
                sid = a.get("session_id") or a["target"]
                if (h, sid) in seen:
                    continue
                out.append({"key": f"inbox:{h}:{sid}", "host": h, "machine": lf["machine"], "sid": sid, "s": None,
                            "live": a, "inbox": ibp, "folder_key": self.entry(lf["machine"], ibp)["key"],
                            "title": live_title(a, harness.get(a.get("harness"))) or None, "prompt": None, "note": notes.get(sid),
                            "seen": now_iso(), "suggest": None})
        order = {"waiting": 0, "working": 1, "idle": 2}
        out.sort(key=lambda r: (order.get((r["live"] or {}).get("state"), 3), -_ts(r["seen"])))
        return out

    async def fetch_inbox(self, host):
        ok, out = await self.call(host, "inbox", "--json", timeout=60)
        try:
            if ok:
                self.inbox[host] = json.loads(out)
                self.changed()
        except ValueError:
            pass

    def folder_rows(self):
        """Remembered folders with live state and `visible`, in the order of the projects screen (hubfolders.folder_rows)."""
        return hubfolders.folder_rows(self.mem["folders"], self.live, self.statuses(), self.online(), self.RECENT_DAYS)

    def statuses(self):
        return {h: d.get("status") for h, d in self.data.items()}

    def autorun_of(self, sp):
        """The running autorun record when it works on this folder's project, else None."""
        return hubfolders.autorun_of(sp, self.statuses(), self.online())

    def marked(self, sp):
        """(host, autorun project) registered for this space's path on its machine, or (None, None)."""
        return hubfolders.marked(sp, self.statuses())

    def known(self, sp):
        """As `marked`, also for a project that is not marked."""
        return hubfolders.known(sp, self.statuses())

    def on_mount(self):
        if self.mem.pop("migrated", False):
            self.save_mem()
        try:
            c = json.loads(core.state("tui_cache.json").read_text())
            for h in self.hosts:
                if h in c.get("status", {}):
                    self.data[h] = {"status": c["status"][h], "ok": None}
            self.summ = {h: v for h, v in c.get("summ", {}).items() if h in self.hosts}
            self.live = c.get("folders", {})
            self.spaces = {tuple(x) for x in c.get("spaces", []) if isinstance(x, list)}
            self.roots.update({(m, p): r for m, p, r in c.get("roots", [])})
            self.inbox = {h: v for h, v in c.get("inbox", {}).items() if h in self.hosts}
        except (OSError, ValueError, AttributeError):
            pass
        self.push_screen(HomeScreen())
        self.set_interval(20, self._tick)
        self.call_after_refresh(self.action_refresh)
        if self.window:
            self.win_task = asyncio.create_task(self.window_main())

    async def window_main(self):
        """--window: serve perchd.sock (show, stop, open), find the own foot window, park it with --park."""
        if await asyncio.to_thread(window.running):  # another window hub won the race: show that one
            await asyncio.to_thread(window.poke, "show")
            return self.exit_now()
        self.win_server = await window.serve(self.window_cmd)
        self.win = window.Window()
        if await self.win.find() and self.park:
            try:
                await self.win.park()
                self.hidden = True
            except window.WindowError:
                pass

    async def window_cmd(self, cmd):
        """One command from perchd.sock."""
        if cmd == "show":
            try:
                await self.win.show()
            except window.WindowError as e:
                return f"error {e}"
            self.shown()
            return "ok"
        if cmd == "stop":
            self.call_later(self.exit_now)
            return "ok"
        if cmd.split(" ", 1)[0] == "open":
            return self.open_from(cmd)
        return f"error unknown command {cmd!r}"

    def open_from(self, cmd):
        """`open HOST NAME-OR-PATH` (hop's closed projects): what Enter on that projects row does, window left hidden."""
        parts = cmd.split(" ", 2)
        if len(parts) < 3 or not parts[2]:
            return "error usage: open HOST NAME-OR-PATH"
        host, what = parts[1], parts[2]
        rows = [sp for sp in self.folder_rows() if host_of(sp["machine"]) == host]
        sp = next((s for s in rows if s["path"] == what), None) or next((s for s in rows if s["name"] == what), None)
        if not sp:
            return f"error no project {what} on {host}"
        self.open_latest(sp["key"])
        return "ok"

    def _tick(self):
        """The 20 s refresh; every HIDDEN_REFRESH s while the resident hub is hidden."""
        if not self.hidden or time.time() - self.last_refresh >= self.HIDDEN_REFRESH:
            self.action_refresh()

    # ------------------------------------------------------------ keys in every screen
    def check_action(self, action, parameters):
        """q closes the hub from anywhere, except while typing in a text field (there it types a q)."""
        if action == "close":  # in the help dialog q closes the dialog (its own binding)
            return not isinstance(self.focused, Input) and not isinstance(self.screen, HelpScreen)
        if action == "answer":
            return self.asking is not None
        if action == "help":
            return (self.asking is None and not isinstance(self.focused, Input) and not isinstance(self.screen, ModalScreen)
                    and hasattr(self.screen, "HELP"))
        if action == "back":
            return len(self.screen_stack) > 2 and not isinstance(self.screen, ModalScreen)
        return True

    def action_help(self):
        """?: a modal with every key of the current screen."""
        self.push_screen(HelpScreen(self.screen.HELP))

    def action_close(self):
        """q: hide the resident hub, else quit."""
        if self.resident:
            return self.hide()
        self.exit_now()

    def hide(self):
        """Resident hub: close the herdr app peek showing it (or park its window in special:perchd) and
        reset to the projects screen.

        Exits instead when perchd's source changed since start (the next start runs the new code), when the
        client is not the herdr app (an hc-tui popup cannot be hidden from inside), when a window hub has no
        Hyprland window, or when the close fails.
        """
        async def go():
            if source_stamp() != self.src_stamp:
                if self.window and getattr(self, "after_jump", False) and self.win and self.win.addr:
                    try:  # quitting for new code: still hand the keyboard to hc-tui
                        await self.win.focus_class("hc-tui")
                    except window.WindowError:
                        pass
                return self.exit_now()
            if self.window:
                try:
                    if not (self.win and self.win.addr):
                        raise window.WindowError("no Hyprland window")
                    await self.win.park()
                except window.WindowError:
                    return self.exit_now()
                if getattr(self, "after_jump", False):
                    self.after_jump = False
                    try:
                        await self.win.focus_class("hc-tui")
                    except window.WindowError:
                        pass
                self.hidden = True
                return await self.reset_view()
            if await asyncio.to_thread(self.backend.client, True) != "herdr-app":
                return self.exit_now()
            try:
                await self.backend.app_hide_peek(os.environ.get("HC_TERMINAL_ID", ""))
            except hc.BackendError:
                return self.exit_now()
            self.hidden = True
            await self.reset_view()
        self.run_worker(go(), group="hide", exclusive=True)

    async def reset_view(self):
        """Back to a clean projects screen: no dialogs or prompts, no filter, cursor on the first project."""
        self.asking = None
        while len(self.screen_stack) > 2:
            await self.pop_screen()
        home = self.screen
        for old in home.query(InlinePrompt):
            old.remove()
        if isinstance(home, HomeScreen):
            home.query_one(FilterLine).close()
            home.query_text, home.moved, home.show_all, home.only_closed, home.only_autorun = "", False, False, False, False
            home.query_one(DataTable).focus()
            home.refresh_view()
        self._keybar()

    async def on_event(self, event):
        """Resident hub shown again (focus-in, a key, a click, a resize): refresh at once."""
        # a window hub learns it is shown from `perchd show`; parking it may resize it, so no Resize there
        shows = (events.AppFocus, events.Key, events.MouseDown) + (() if self.window else (events.Resize,))
        if self.hidden and isinstance(event, shows):
            self.shown()
        await super().on_event(event)

    def shown(self):
        """The hidden hub is visible again: refresh unless the last refresh is under 2 s old."""
        self.hidden = False
        if time.time() - self.last_refresh > 2:
            self.action_refresh()
        self.changed()

    def exit_now(self):
        """Quit at once: kill hc/ssh subprocesses, restore the terminal, exit without waiting for workers.

        Textual's own exit joins its key-reader thread (about 0.2 s); here the
        restore sequences go through Textual's writer thread (so they come
        after any frame still queued), the tty modes are put back, and the
        process ends.
        """
        hc.kill_all()
        d = self._driver
        w = getattr(d, "_writer_thread", None)
        if w is None or not hasattr(d, "attrs_before"):
            return self.exit()
        import os
        import termios
        try:
            d._disable_mouse_support()
            d._disable_bracketed_paste()
            d._enable_line_wrap()
            d._disable_in_band_window_resize()
            d.write("\x1b[<u\x1b[?1049l\x1b[?25h\x1b[?1004l")
            w.stop()
            if d.attrs_before is not None:
                termios.tcsetattr(d.fileno, termios.TCSANOW, d.attrs_before)
            termios.tcflush(d.fileno, termios.TCIFLUSH)
        finally:
            os._exit(0)

    def action_back(self):
        self.pop_screen()

    def ask(self, question, on_yes, on_no=None):
        """Inline y/n question in the key bar (instead of a dialog); y runs on_yes, n or Esc on_no (or nothing)."""
        self.asking = (question, on_yes, on_no)
        self._keybar()

    def action_answer(self, yes):
        q, fn, no = self.asking
        self.asking = None
        self._keybar()
        if yes:
            fn()
        elif no and yes is not None:
            no()

    def prompt(self, label, value, on_done):
        """Inline one-line text field above the key bar; on_done(text), not called on Esc."""
        for old in self.screen.query(InlinePrompt):
            old.remove()
        self.screen.mount(InlinePrompt(label, value, lambda v: v is not None and on_done(v)),
                          before=self.screen.query_one(KeyBar))

    def _keybar(self):
        for kb in self.screen.query(KeyBar):
            kb.refresh(layout=True)

    async def action_quit(self):
        self.action_close()

    # ------------------------------------------------------------ data access
    def online(self):
        return [h for h in self.hosts if self.data[h]["status"] and self.data[h]["ok"] is not False]

    def main_status(self):
        hs = self.online() or [h for h in self.hosts if self.data[h]["status"]]
        return self.data[hs[0]]["status"] if hs else None

    def changed(self):
        """Tell the visible screen to redraw from the current data."""
        if hasattr(self.screen, "refresh_view"):
            try:
                self.screen.refresh_view()
            except NoMatches:  # a screen just pushed and not composed yet; its on_mount draws it
                pass

    # ------------------------------------------------------------ remote calls
    def cmd(self, host, *args):
        if host == "local":
            return [sys.executable, "-m", "perchd", *args]
        return ["ssh", *self.SSH_OPTS, host, f"{self.remote_cmd} {shlex.join(args)}"]

    async def call(self, host, *args, timeout=15, stdin=None, raw=False):
        """Run `perchd ARGS` on a host; return (ok, stdout or error text); `raw`: stdout as bytes (a tar stream)."""
        p = None
        try:
            p = await asyncio.create_subprocess_exec(
                *self.cmd(host, *args), stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            PROCS.add(p)
            out, err = await asyncio.wait_for(p.communicate(stdin), timeout)
            if p.returncode == 0 and raw:
                return True, out
            return p.returncode == 0, (out if p.returncode == 0 else err or out).decode(errors="replace")
        except (OSError, asyncio.TimeoutError) as e:
            return False, str(e) or "timeout"
        finally:
            PROCS.discard(p)

    async def fetch(self, host):
        ok, out = await self.call(host, "status", "--json", "--as", host)
        try:
            st = json.loads(out) if ok else None
        except ValueError:
            st = None
        self.data[host] = {"status": st or self.data[host]["status"], "ok": st is not None,
                           "error": None if st else out.strip()}
        self.changed()

    def host_problems(self):
        """[(host, one-line reason)] for hosts whose perchd did not answer."""
        out = []
        for h in self.hosts:
            d = self.data[h]
            if d["ok"] is not False:
                continue
            e = (d.get("error") or "").lower()
            if "not found" in e or "no such file" in e or "exit status 127" in e:
                out.append((h, f"perchd not installed — run perchd deploy {h}"))
            elif "timeout" in e or "could not resolve" in e or "connection" in e or "permission denied" in e:
                out.append((h, f"unreachable ({(d.get('error') or '').splitlines()[-1][:60]})"))
            else:
                out.append((h, f"perchd failed: {(d.get('error') or 'no answer').splitlines()[-1][:80]}"))
        return out

    # ------------------------------------------------------------ accounts (by email, merged over hosts)
    def accounts(self):
        """Every account once, by email: usage from the newest host sample, today's spend the highest seen."""
        merged = {}
        for h in self.online():
            for a in self.data[h]["status"]["accounts"]:
                m = merged.get(a["email"])
                if m is None:
                    merged[a["email"]] = {**a, "hosts": [h]}
                    continue
                m["hosts"].append(h)
                m["spend_today"] = max(m["spend_today"], a["spend_today"])
                m["eligible"] = m["eligible"] or a["eligible"]
                m["reason"] = None if m["eligible"] else m["reason"]
                m["alias"] = m.get("alias") or a.get("alias")
        return list(merged.values())

    def acc_label(self, email):
        """Alias if any host has one for the account, else the email's local part."""
        if not email or email == "auto":
            return "auto"
        for h in self.online():
            for a in self.data[h]["status"]["accounts"]:
                if a["email"] == email and a.get("alias"):
                    return a["alias"]
        return email.split("@")[0] if "@" in email else f"#{email}"

    def acc_email(self, host, number):
        """Email of cswap account `number` on `host`, or None."""
        st = self.data.get(host, {}).get("status") or {}
        return next((a["email"] for a in st.get("accounts", []) if a.get("number") == str(number)), None)

    def acc_number(self, host, email):
        """cswap number of account `email` on `host` (numbers differ per machine), or None."""
        st = self.data.get(host, {}).get("status") or {}
        return next((a["number"] for a in st.get("accounts", []) if a["email"] == email), None)

    async def fetch_live_ids(self, host):
        """`perchd live-ids` of a host into self.live_ids (in-process here); None when its perchd lacks it.

        A perchd without the command is asked again only after 5 minutes (as for --harness).
        """
        if host == "local":
            try:
                self.live_ids[host] = await asyncio.to_thread(harness.live_ids)
            except Exception:  # noqa: BLE001 - live rows then go without session ids, as before
                self.live_ids[host] = None
            return
        if self.data[host]["ok"] is False or self.no_live_ids.get(host, 0) >= time.time():
            return
        ok, out = await self.call(host, "live-ids", "--json", timeout=8)
        if not ok and "invalid choice" in out:
            self.no_live_ids[host] = time.time() + 300
        try:
            self.live_ids[host] = json.loads(out) if ok else None
        except ValueError:
            self.live_ids[host] = None

    async def refresh_live_ids(self):
        """Fetch every host's live-ids, then redraw the live folders with them (the snapshot shows first)."""
        await asyncio.gather(*(self.fetch_live_ids(h) for h in self.hosts))
        if self.snap:
            self.apply_live()

    async def fetch_live(self):
        """Live project folders with their agents, on every machine, from one hc connection.

        Agents get their session ids from each machine's `perchd live-ids`: the last ones known at once,
        fresh ones when they arrive (a slow host does not hold up the live view).
        """
        self.run_worker(self.refresh_live_ids(), group="live-ids", exclusive=True)
        try:
            snap = await self.backend.snapshot()
        except hc.BackendError as e:
            return self.notify(f"hc: {e}", severity="error", timeout=6)
        self.snap = snap
        for t in snap.get("terminals", []):
            m = hc.hcdoc.machine_of(t["address"])
            if m and (c := hc.term_cwd(t)):
                self.root_of(m, c)
        for f in self.mem["folders"].values():
            if f.get("machine"):
                self.root_of(f["machine"], f["path"])
        if self.want_roots:
            await self.resolve_roots()
            self.rekey_mem()
        self.apply_live()

    def apply_live(self):
        """Live folders from the last hc snapshot and the live-ids known now."""
        snap = self.snap
        folders = hc.folders_of(snap, self.root_of, lambda m: self.live_ids.get(host_of(m)))
        self.live = {f["key"]: f for f in folders}
        self.spaces = hc.live_spaces(snap)
        self.remember(folders)
        self.changed()

    async def call_harness(self, host, *args, timeout=60):
        """`perchd ARGS --harness all` (sessions of every agent); a perchd too old for the flag gets ARGS
        alone (Claude Code only), and is asked again in 5 minutes."""
        if self.old_perchd.get(host, 0) < time.time():
            ok, out = await self.call(host, *args, "--harness", "all", timeout=timeout)
            if ok or not any(x in out for x in ("unrecognized arguments", "invalid choice")):
                return ok, out
            self.old_perchd[host] = time.time() + 300
        return await self.call(host, *args, timeout=timeout)

    async def fetch_recent(self, host):
        ok, out = await self.call_harness(host, "sessions", "--recent", str(self.RECENT_DAYS), "--json", timeout=60)
        try:
            rows = json.loads(out) if ok else None
        except ValueError:
            rows = None
        if rows is not None:
            self.remember_recent(host, rows)
            self.changed()

    async def fetch_summary(self, host):
        ok, out = await self.call(host, "sessions", "--json", timeout=120)
        if ok:
            try:
                self.summ[host] = json.loads(out)
            except ValueError:
                pass
        self.changed()

    def action_refresh(self):
        self.last_refresh = time.time()
        self.run_worker(self._refresh(), group="fetch", exclusive=True)

    async def _refresh(self):
        """Every host on its own: its status, then (when it answered) its sessions, tokens and inbox.
        An offline host waits for its ssh timeout without holding up the others."""
        async def host(h):
            await self.fetch(h)
            if self.data[h]["ok"]:
                await asyncio.gather(self.fetch_summary(h), self.fetch_recent(h), self.fetch_inbox(h))
        await asyncio.gather(self.fetch_live(), *(host(h) for h in self.hosts))
        self.updated = time.time()
        self.changed()
        self.save_cache()

    def save_cache(self):
        cache = {"status": {h: d["status"] for h, d in self.data.items() if d["status"]},
                 "summ": self.summ, "folders": self.live, "spaces": sorted(self.spaces, key=str),
                 "roots": [[m, p, r] for (m, p), r in self.roots.items() if m], "inbox": self.inbox}
        core.state("tui_cache.json").write_text(json.dumps(cache))

    def send(self, host, *args, then=None, result=None, failed=None):
        """Fire a perchd command; report a failure as a notification and refresh the state.

        `result(out)` gets the command's output on success. A perchd that does not know
        the command (argparse error) gets the "too old" message.
        """
        async def go():
            ok, out = await self.call(host, *args)
            if not ok:
                err = out.strip()
                if any(x in err for x in ("invalid choice", "unrecognized arguments", "arguments are required")):
                    msg = f"perchd on {host} is too old for this; run perchd deploy {host}"
                else:
                    msg = f"{host}: {err[:200] or 'failed'}"
                self.notify(msg, severity="error")
                if failed:
                    failed()
                self.action_refresh()  # the optimistic state change was wrong
                return
            if result:
                result(out)
            if then:
                then()
        self.run_worker(go(), group="send")

    def debounce(self, key, delay, fn):
        """Run fn after `delay` s unless the same key is touched again."""
        self.pending[key] = fn

        def flush():
            if self.pending.get(key) is fn:
                self.pending.pop(key)()
        self.set_timer(delay, flush)

    # ------------------------------------------------------------ sessions
    def target_space(self, key):
        """Raw hc-tui space for a new terminal of a folder: where most of its live terminals are, else the
        space it last opened in when that space still has terminals, else None (a new space)."""
        f = self.mem["folders"][key]
        lf = self.live.get(key)
        if lf and lf.get("spaces"):
            return max(lf["spaces"], key=lf["spaces"].get)
        last = f.get("last_space")
        return last if last and (f["machine"], last) in self.spaces else None

    async def fetch_past(self, key):
        """Fetch the past sessions of folder `key` from its machine into self.past.

        Returns None on success, else a short reason (the machine is down, or the call failed).
        """
        sp = self.mem["folders"][key]
        h = host_of(sp["machine"])
        if h not in self.hosts or self.data[h]["ok"] is False:
            self.past[key] = []
            return dict(self.host_problems()).get(h, "not in hosts.toml")
        ok, out = await self.call_harness(h, "sessions", "--json", sp["path"], timeout=60)
        if ok:
            try:
                self.past[key] = json.loads(out)
            except ValueError:
                pass
            return None
        self.notify(f"sessions on {h}: {out.strip()[-160:]}", severity="error")
        return out.strip()[-160:]

    def open_latest(self, key):
        """Enter on a project: focus its best live agent (waiting, then working, then idle), else a live
        terminal without an agent, else resume its newest past session; no session at all opens the list."""
        lf = self.live.get(key) or {}
        agents = lf.get("agents") or []
        if agents:
            order = {"waiting": 0, "working": 1, "idle": 2}
            a = min(agents, key=lambda x: order.get(x["state"], 3))  # min keeps the first of equals
            return self.jump(key, a)
        if lf.get("shells"):
            return self.jump(key, {"target": lf["shells"][0]})
        if key in self.past:
            return self.resume_newest(key)
        self.notify("opening latest session...")

        async def go():
            why = await self.fetch_past(key)
            if key in self.past:
                self.resume_newest(key)
            elif why:
                self.reveal()
                self.notify(f"no past sessions: {why}", severity="error")
        self.run_worker(go(), group="latest", exclusive=True)

    def reveal(self):
        """A parked window hub that must show something (hop opened a project with no session): bring it up."""
        if not (self.window and self.hidden and self.win and self.win.addr):
            return

        async def go():
            try:
                await self.win.show()
                self.shown()
            except window.WindowError:
                pass
        self.run_worker(go(), group="reveal", exclusive=True)

    def resume_newest(self, key):
        """Resume the folder's newest past session, of whichever agent, with that agent (claude or agy)."""
        past = self.past.get(key) or []
        if past:
            return self.resume(key, max(past, key=lambda s: _ts(s["last_activity"])))
        self.reveal()
        self.push_screen(ProjectScreen(key))

    def resume(self, key, s):
        """Resume past session `s` ({id, harness, profile_account}) of folder `key` with its own agent."""
        self.jump(key, None, self.session_argv(key, s), sid=s["id"])

    def jump(self, key, live=None, argv=None, sid=None):
        """Show a session in the client (hc-tui or the herdr app), or attach in place when none runs.

        With a client (hosts.toml `client`, default: hc-tui if it runs, else the herdr app): a live session
        is focused (its space and tab); a new or resumed one opens as a new tab (see target_space) or in a
        new space named after the folder. In popup mode the hub then exits so the popup closes. `sid` is
        the session that `argv` resumes: when it is live somewhere, that terminal is shown instead.
        """
        f = self.mem["folders"][key]
        if sid and (a := self.live_sessions().get(sid)):  # never resume a session that is live somewhere
            live, argv = a, None

        async def go():
            b = self.backend
            try:
                client = await asyncio.to_thread(b.client, self.popup)
                if client == "attach":
                    addr = live["target"] if live else await b.open(f["machine"], f["path"], argv)
                    return self.attach(addr)
                name = "~" if hc.is_home(f["path"]) else f["name"]
                if live:
                    if client == "herdr-app":
                        await b.app_focus(live["target"])
                    else:
                        await b.focus(live["target"])
                    msg = f"focused {live['target']} in {client}"
                elif client == "herdr-app":
                    space = await b.app_space(f["machine"], f["path"], self.target_space(key))
                    if space:
                        addr = await b.app_open_tab(f["machine"], space, f["path"], argv, name)
                        f["last_space"] = space
                        msg = f"opened {addr} in a new tab"
                    else:
                        addr, f["last_space"] = await b.app_new_space(f["machine"], f["path"], argv, name)
                        msg = f"opened {addr} in a new space {name}"
                elif space := self.target_space(key):
                    addr = await b.open_tab(f["machine"], space, f["path"], argv)
                    f["last_space"] = space
                    msg = f"opened {addr} in a new tab"
                else:
                    addr, f["last_space"] = await b.new_space(f["machine"], f["path"], argv, name)
                    msg = f"opened {addr} in a new space {name}"
                self.save_mem()
            except hc.BackendError as e:
                return self.notify(str(e), severity="error", timeout=8)
            if self.popup:
                self.after_jump = True  # a window hub hands the keyboard to hc-tui once it is parked
                return self.action_close()  # resident: hides
            self.notify(msg)
            self.action_refresh()
        self.run_worker(go(), group="jump", exclusive=True)

    def move_session(self, key, sid, target, live, past=None, machine="same", mkdir=False, git_init=False,
                     resume=False):
        """Move a session to another folder; a live (idle) one is ended first and resumed there.

        On the same machine `perchd move-session` runs there (ssh for a
        remote one). To another machine the hub pipes `export-session` from the
        source into `import-session` on the target (which rewrites the cwd
        fields and puts the files in the default ~/.claude), then
        `retire-session` moves the source files to moved-backups.
        """
        hn = harness.get((live or past or {}).get("harness"))
        if "move" not in hn.caps:
            return self.notify(f"only Claude Code sessions move; this is {hn.label}", severity="warning")
        f = self.mem["folders"][key]
        dm = f["machine"] if machine == "same" else (machine or None)
        h, dh = host_of(f["machine"]), host_of(dm)
        for x in {h, dh}:
            if x not in self.hosts:
                return self.notify(f"perchd is not set up on {x} (hosts.toml); cannot move sessions there",
                                   severity="warning")
        other = dh != h

        async def go():
            if other:
                ok, out = await self.call(dh, "import-session", target, "--check", timeout=30)
                if not ok:
                    cmd = self.sync_cmd.format(path=f["path"], source=h, host=dh, target=target)
                    return self.ask(f"{target} does not exist on {dh}. show the command that syncs the folder first?",
                                    lambda: self.notify(f"run:  {cmd}   then press M again", timeout=30))
            if live:
                try:
                    await self.backend.kill(live["target"])
                except hc.BackendError as e:
                    return self.notify(str(e), severity="error", timeout=8)
                await asyncio.sleep(1.0)  # let claude finish its last transcript write
            if other:
                ok, pkg = await self.call(h, "export-session", sid, "--from", f["path"], timeout=120)
                if not ok:
                    return self.notify(f"export: {pkg.strip()[-200:]}", severity="error", timeout=10)
                ok, out = await self.call(dh, "import-session", target, stdin=pkg.encode(), timeout=120)
                if not ok:
                    return self.notify(f"import on {dh}: {out.strip()[-200:]}", severity="error", timeout=10)
                res = json.loads(out)
                ok, out2 = await self.call(h, "retire-session", sid, timeout=60)
                if not ok:
                    self.notify(f"copied, but the source copy on {h} stayed: {out2.strip()[-160:]}", severity="warning")
                res["profile_account"] = None
            else:
                args = ["move-session", sid, target, "--from", f["path"]] + (["--mkdir"] if mkdir else []) + \
                    (["--git-init"] if git_init else [])
                ok, out = await self.call(h, *args, timeout=60)
                if not ok:
                    return self.notify(f"move: {out.strip()[-200:]}", severity="error", timeout=10)
                res = json.loads(out)
            dest = self.entry(dm, res["new_root"])
            self.save_mem()
            self.past.pop(key, None)
            self.past.pop(dest["key"], None)
            note = f" (it was in cswap profile {res['was_profile']}; now in the default ~/.claude on {dh})" \
                if other and res.get("was_profile") else ""
            self.notify(f"moved {sid[:8]} to {dest['name']}{' on ' + dh if other else ''} "
                        f"({res['rewritten']} cwd fields rewritten){note}", timeout=8 if note else 4)
            if isinstance(self.screen, ProjectScreen):
                self.screen.load()
            self.action_refresh()
            if live or resume:
                await self.fetch_live()
                prof = None if other else (res.get("profile_account") or (past or {}).get("profile_account"))
                self.resume(dest["key"], {"id": sid, "profile_account": prof})
        self.run_worker(go(), group="move")

    # ------------------------------------------------------------ handoff: a project to another machine
    def handoff(self, key):
        """T: open the handoff screen for folder `key` (the source is its machine, the target is picked)."""
        f = self.mem["folders"][key]
        if folders_is_home(f["path"]):
            return self.notify("a home folder is not sent; pick a project folder", severity="warning")
        h = host_of(f["machine"])
        if h not in self.hosts:
            return self.notify(f"perchd is not set up on {h} (hosts.toml)", severity="warning")
        if len(self.hosts) < 2:
            return self.notify("hosts.toml lists no other machine", severity="warning")
        if h not in self.online():
            return self.notify(f"{h} is offline", severity="warning")
        self.push_screen(HandoffScreen(key))

    async def handoff_json(self, host, *args):
        ok, out = await self.call(host, *args, timeout=60)
        try:
            return json.loads(out) if ok else None
        except ValueError:
            return None

    @staticmethod
    def handoff_target_path(path, src_home):
        """The folder's path on the target: `~/...` when it is below the source user's home, else the same."""
        h = (src_home or "").rstrip("/")
        return "~" + path[len(h):] if h and (path == h or path.startswith(h + "/")) else path

    async def handoff_target_info(self, key, target):
        """`project-info` of the folder on `target` (None when the call fails)."""
        f = self.mem["folders"][key]
        src = await self.handoff_json(host_of(f["machine"]), "project-info", f["path"], "--json")
        if not src:
            return None
        return await self.handoff_json(target, "project-info", self.handoff_target_path(f["path"], src["home"]), "--json")

    async def handoff_plan(self, key, target):
        """What sending folder `key` to `target` would do: {path, tpath, size, new, git, behind, sessions, live,
        custom, pyproject, stop: [lines, empty when it may go on], src, dst, key}.

        Stops (`stop` has lines) when the target's commits are not all in this copy, when the target has
        uncommitted changes, when the target folder has files but git cannot compare them, and above 2 GB.
        """
        from perchd import handoff
        f = self.mem["folders"][key]
        h, path = host_of(f["machine"]), f["path"]
        plan = {"key": key, "src": h, "dst": target, "path": path, "size": 0, "new": True, "git": False, "behind": 0,
                "sessions": [], "live": 0, "custom": False, "pyproject": False, "stop": [], "newest": None}
        src = await self.handoff_json(h, "project-info", path, "--json")
        if not src or not src["exists"]:
            plan["stop"] = [f"cannot read {path} on {h}"]
            return plan
        tpath = self.handoff_target_path(path, src["home"])
        tgt = await self.handoff_json(target, "project-info", tpath, "--json")
        if not tgt:
            plan["stop"] = [f"cannot reach perchd on {target} (is it deployed there? perchd deploy {target})"]
            return plan
        plan.update(tpath=tpath, target_abs=tgt["path"], size=src["size"], pyproject=src["pyproject"], git=src["git"], custom=src["custom"],
                    new=not tgt["exists"] or tgt["empty"])
        ok, out = await self.call(h, "sessions", path, "--json", "--limit", "1000", timeout=60)
        try:
            past = json.loads(out) if ok else []
        except ValueError:
            past = []
        plan["sessions"] = [s["id"] for s in sorted(past, key=lambda s: s["last_activity"] or "", reverse=True)
                            if (s.get("harness") or "claude") == "claude"]
        liveids = {a["session_id"] for a in (self.live.get(key) or {}).get("agents") or [] if a.get("session_id")}
        plan["live"] = len([i for i in plan["sessions"] if i in liveids])
        stop = plan["stop"]
        if src["size"] > handoff.MAX_BYTES:
            stop.append(f"too big: {fmt_bytes(src['size'])}; the hub sends up to 2 GB. Leave big data out with a "
                        f".handoff-exclude file in the folder")
        if not plan["new"]:
            if src["git"] and tgt["git"]:
                if tgt["head"] and (rel := await self.handoff_json(h, "project-info", path, "--json", "--base", tgt["head"])):
                    plan["behind"] = rel.get("behind", 0)
                    if not rel.get("base_is_ancestor"):
                        back = await self.handoff_json(target, "project-info", tpath, "--json", "--base", src["head"] or "")
                        stop.append(f"{target} has commits this copy lacks")
                        stop += [f"  {x}" for x in (back or {}).get("extra", [])[:3]]
                        stop.append(f"bring them here first (T on {target}'s row), then send again")
                if tgt["dirty"]:  # only files that differ from the source's copy count (a send leaves its own behind)
                    args = [a for f in tgt["dirty"] for a in ("--hash", f)]
                    mine = (await self.handoff_json(h, "project-info", path, "--json", *args) or {}).get("hashes", {})
                    diff = [f for f in tgt["dirty"] if mine.get(f) is None or mine[f] != tgt["hashes"].get(f)]
                    if diff:
                        stop.append(f"{target} has uncommitted changes that differ from this copy")
                        stop += [f"  {x}" for x in diff[:3]]
            else:
                stop.append(f"{tgt['path']} on {target} already has files and git cannot compare them")
                stop.append("empty or remove that folder there, then send again")
        return plan

    async def handoff_send(self, plan, progress):
        """Copy the folder, then every Claude session, from plan['src'] to plan['dst']; register the folder there.

        `progress([(text, done)])` is called after each step. Returns {key, resume, pyproject} or None
        after a notification when something failed. Nothing is deleted anywhere, no session is stopped.
        """
        h, dh, path, tpath = plan["src"], plan["dst"], plan["path"], plan["tpath"]
        lines = [("packing the folder", False)]
        progress(lines)
        ok, tgz = await self.call(h, "pack-project", path, timeout=1800, raw=True)
        if not ok:
            return self.notify(f"pack on {h}: {tgz.strip()[-200:]}", severity="error", timeout=10)
        ok, out = await self.call(dh, "unpack-project", tpath, stdin=tgz, timeout=1800)
        if not ok:
            return self.notify(f"unpack on {dh}: {out.strip()[-200:]}", severity="error", timeout=10)
        lines = [(f"folder {fmt_bytes(plan['size'])}", True)]
        ids, kept, both = plan["sessions"], 0, 0
        for i, sid in enumerate(ids):
            progress(lines + [(f"sessions {i} of {len(ids)}", False)])
            ok, pkg = await self.call(h, "export-session", sid, "--from", path, timeout=120)
            if not ok:
                return self.notify(f"export {sid[:8]}: {pkg.strip()[-200:]}", severity="error", timeout=10)
            ok, out = await self.call(dh, "import-session", plan["target_abs"], "--replace-if-prefix",
                                      stdin=pkg.encode(), timeout=120)
            if not ok:
                return self.notify(f"import on {dh}: {out.strip()[-200:]}", severity="error", timeout=10)
            try:
                st = json.loads(out).get("status")
            except ValueError:
                st = None
            both += st == "both-changed"
            kept += st in ("same", "newer-here")
        if ids:
            note = [f"{both} changed on both sides, kept" if both else "",
                    f"{kept} already there, kept" if kept else ""]
            note = ", ".join(x for x in note if x)
            lines.append((f"sessions {len(ids)} of {len(ids)}" + (f" ({note})" if note else ""), True))
        dest = self.entry(None if dh == "local" else dh, plan["target_abs"])
        self.save_mem()
        self.past.pop(dest["key"], None)
        self.action_refresh()
        progress(lines)
        return {"key": dest["key"], "resume": ids[0] if ids else None, "pyproject": plan["pyproject"]}

    # ------------------------------------------------------------ sessions: shared by home (inbox) and project screens
    async def conversation(self, machine, ref):
        """({items}, None) or (None, error) for a session id or transcript file on a machine."""
        h = host_of(machine)
        if h == "local" and not machine:
            try:
                return await asyncio.to_thread(sessions.transcript, ref), None
            except (ValueError, OSError) as e:
                return None, str(e)
        ok, out = await self.call(h, "transcript", "--json", ref, timeout=30)
        try:
            return (json.loads(out), None) if ok else (None, out.strip())
        except ValueError:
            return None, out.strip()

    def session_argv(self, key, resume=None, name=None):
        """argv that starts (or resumes) an agent in folder `key`: Claude Code, or harness `name` (a resumed
        session's own `harness` wins).

        A Claude transcript stored in a cswap profile is resumed under that account;
        otherwise the autorun project's account when the folder is marked, or
        plain claude. `--share-history` makes the profile use
        ~/.claude/projects, so a session is found whichever account wrote it.
        Another agent runs plain, with the command its machine found and the project's `<name>_args`.
        """
        hn = harness.get((resume or {}).get("harness") or name)
        if hn is not harness.CLAUDE:
            f = self.mem["folders"].get(key) or {}
            st = (self.data.get(host_of(f.get("machine"))) or {}).get("status") or {}
            conf = {**(st.get("config") or {})}
            found = ((st.get("harnesses") or {}).get(hn.name) or {})
            if found.get("found"):
                conf[hn.cmd_key] = found["cmd"]
            p = self.marked(f)[1]
            flags = (p or {}).get(hn.args_key) or core.PROJECT_DEFAULTS.get(hn.args_key, [])
            return hn.argv(conf, flags, (resume or {}).get("id"))
        h, p = self.marked(self.mem["folders"].get(key))
        acc = (resume or {}).get("profile_account")  # a cswap profile number on the folder's machine
        if not acc and p and str(p.get("account")) != "auto":
            acc = self.acc_number(h, str(p["account"]))  # the pinned email -> this machine's number
            if acc is None:
                self.notify(f"account {p['account']} is not on {h}; starting plain claude", severity="warning")
        f = self.mem["folders"].get(key) or {}
        conf = ((self.data.get(host_of(f.get("machine"))) or {}).get("status") or {}).get("config") or {}
        # the project's claude_args (default --dangerously-skip-permissions), so the mode never
        # depends on that host's settings.json or on the mode a resumed session last had
        flags = (p or {}).get("claude_args") or core.PROJECT_DEFAULTS["claude_args"]
        args = [*flags, *(["--resume", resume["id"]] if resume else [])]
        if acc:
            return [conf.get("cswap_cmd") or "cswap", "run", acc, "--share-history", "--", *args]
        return [conf.get("claude_cmd") or "claude", *args]

    def edit_note(self, sid, then):
        if not sid:
            return self.notify("this session has no session id yet", severity="warning")
        notes = self.mem["notes"]

        def done(text):
            if text:
                notes[sid] = text
            else:
                notes.pop(sid, None)
            self.save_mem()
            then()
        self.prompt("note: ", notes.get(sid, ""), done)

    def move_flow(self, key, live, past, resume=False):
        """M: pick a folder (any machine) for a session of folder `key`, confirm inline, move it."""
        hn = harness.get((live or past or {}).get("harness"))
        if "move" not in hn.caps:
            return self.notify(f"only Claude Code sessions move; this is {hn.label}", severity="warning")
        sid = live.get("session_id") if live else past["id"]
        if not sid:
            return self.notify("this session has no Claude session id yet", severity="warning")
        if live and live["state"] != "idle":
            return self.notify(f"{live['target']} is {live['state']}; a live session moves only when idle",
                               severity="warning")
        sp = self.mem["folders"][key]
        others = [f for f in self.mem["folders"].values() if f["key"] != key and not self.in_inbox(f)]

        def picked(t):
            if t:
                self.confirm_move(key, sid, t.get("machine"), t["path"], live, past)
        self.push_screen(FolderPicker(others, sp["machine"]), picked)

    def confirm_move(self, key, sid, machine, path, live, past, mkdir=False, git_init=False, resume=False):
        sp = self.mem["folders"][key]
        where = "" if (machine or None) == (sp["machine"] or None) else f" on {machine or 'local'}"
        name = folder_name(path) + where
        what = (f"end {live['target']}, move its session to {name} and resume it there?" if live
                else f"move session {sid[:8]} to {name}?")
        self.ask(what, lambda: self.move_session(key, sid, path, live, past, machine=machine, mkdir=mkdir,
                                                 git_init=git_init, resume=resume))

    def attach(self, addr):
        try:
            with self.suspend():
                rc = self.backend.attach(addr)
        except hc.BackendError as e:
            return self.notify(str(e), severity="error", timeout=8)
        except Exception as e:  # SuspendNotSupported (headless tests, some terminals)
            return self.notify(f"cannot leave the hub screen here ({type(e).__name__}): "
                               f"run `{shlex.join(self.backend.attach_argv(addr))}`", severity="warning", timeout=10)
        self.notify(f"back from {addr}" + (f" (hc attach exit {rc})" if rc else ""))
        self.action_refresh()

    def kill(self, addr):
        async def go():
            try:
                await self.backend.kill(addr)
            except hc.BackendError as e:
                return self.notify(str(e), severity="error", timeout=8)
            self.notify(f"ended {addr}")
            await self.fetch_live()
        self.run_worker(go(), group="kill")

    # ------------------------------------------------------------ autorun (marked projects)
    def current(self):
        return self.screen.current() if hasattr(self.screen, "current") else (None, None)

    def cur_space(self):
        s = self.screen
        return s.space() if isinstance(s, HomeScreen) else s.sp if isinstance(s, ProjectScreen) else None

    def unmarked(self):
        self.notify("autorun is off for this project: m marks it", severity="warning")

    def action_mark(self):
        """m: mark the folder for autorun on its machine, or unmark it (no confirm: m again restores it)."""
        sp = self.cur_space()
        if not sp:
            return
        h = host_of(sp["machine"])
        if h not in self.hosts or not self.data[h]["status"]:
            return self.notify(f"perchd is not set up on {h} (hosts.toml)", severity="warning")
        _, p = self.marked(sp)
        if p:  # unmark: autorun off at once; settings stay in the host config (marked = false)
            self.set_project(h, p, "marked", False)
            return self.notify(f"autorun off · {p['name']}  (m turns it back on)")
        old = next((x for x in self.data[h]["status"]["projects"] if x["path"] == sp["path"]), None)
        if old:  # marked before: the same settings come back
            self.set_project(h, old, "marked", True)
            return self.notify(f"autorun on · {old['name']}  (priority {old['priority']})")
        names = {x["name"] for x in self.data[h]["status"]["projects"]}
        base = "".join(c if c.isalnum() or c in "-_." else "-" for c in sp["name"]) or "project"
        name, i = base, 2
        while name in names:
            name, i = f"{base}-{i}", i + 1
        self.send(h, "add", name, sp["path"], "--autorun", "on", "--priority", "50", "--account", "auto",
                  then=self.action_refresh)
        self.notify(f"{name}: marked for autorun on {h} (priority 50, account auto)")

    def set_project(self, h, p, key, value, delay=0.0):
        """Optimistically change a project field and send it (debounced by delay)."""
        p[key] = value
        self.changed()
        send = lambda: self.send(h, "set", "project", p["name"], key, json.dumps(value))
        self.debounce((h, p["name"], key), delay, send) if delay else send()

    def action_prio(self, delta):
        h, p = self.current()
        if not p:
            return self.unmarked()
        self.set_project(h, p, "priority", min(100, max(0, p["priority"] + delta)), delay=0.6)

    def action_toggle_project(self):
        h, p = self.current()
        if not p:
            return self.unmarked()
        if p["state"] in ("ready", "paused"):
            p["state"] = "ready" if p["paused"] else "paused"
        self.set_project(h, p, "paused", not p["paused"])

    def action_cycle_account(self):
        h, p = self.current()
        if not p:
            return self.unmarked()
        opts = ["auto"] + [a["email"] for a in self.data[h]["status"]["accounts"]]
        cur = str(p.get("account", "auto"))
        self.set_project(h, p, "account", opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else "auto", 0.6)

    def action_run_now(self):
        h, p = self.current()
        if not p and self.cur_space():
            h, p = self.known(self.cur_space())  # an unmarked project runs by hand too
        if not p:
            return self.unmarked()
        p["state"] = "starting"
        self.changed()
        if p.get("sync"):
            self.notify(f"{p['name']}: {p['sync']}; it is checked again now", severity="warning")
        self.notify(f"autorun: asking {h} to start {p['name']}")
        self.send(h, "run-now", p["name"], result=lambda out: self.notify(out.strip().splitlines()[-1] if out.strip() else "started"))
        self.set_timer(3, self.action_refresh)

    def action_unblock(self):
        h, p = self.current()
        if p and p["blocked"]:
            p["blocked"], p["state"] = None, "ready"
            self.changed()
            self.send(h, "unblock", p["name"])

    def action_answer_blocked(self):
        """w: answer the BLOCKED question of the cursor project; `perchd answer` keeps it, unblocks and asks for a run."""
        h, p = self.current()
        if not p:
            return self.unmarked()
        if not p["blocked"]:
            return self.notify(f"{p['name']} is not blocked")
        name, was = p["name"], (p["blocked"], p["state"])

        def done(text):
            if not (text or "").strip():
                return
            p["blocked"], p["state"] = None, "ready"
            self.changed()

            def failed_back():  # a failed call changed nothing on the machine
                p["blocked"], p["state"] = was
                self.changed()
            self.send(h, "answer", name, f"--note={text.strip()}", failed=failed_back,
                      result=lambda out: self.notify(out.strip().splitlines()[-1] if out.strip() else "answered"))
        self.push_screen(AnswerScreen(f"Answer {name} ({h})", was[0], "your answer, Enter sends"), done)

    def action_show_log(self):
        h, p = self.current()
        if not p:
            return self.unmarked()

        async def go():
            ok, out = await self.call(h, "log", p["name"])
            self.push_screen(LogScreen(f"{p['name']} on {h}: last autorun", out or "(nothing)"))
        self.run_worker(go())

    def action_project_form(self):
        h, p = self.current()
        if not p:
            return self.unmarked()
        from perchd.admin import ProjectEditScreen
        accs = [a["email"] for a in self.accounts()]
        self.push_screen(ProjectEditScreen(self.online() or self.hosts, accs, h, p))

    # ------------------------------------------------------------ global actions
    def set_cap(self, email, day, value):
        """Optimistically set the allowance of Day `day` (1..7) of an account (by email) on all hosts (debounced)."""
        for h in self.online():
            st = self.data[h]["status"]
            old = core.allowance_for(st["config"], email, day)
            st["config"].setdefault("allowance", {}).setdefault(email, {})[str(day)] = value
            for a in st["accounts"]:
                if a["email"] == email and day <= (a.get("day_index") or 1):
                    a["allowed"] = round(a.get("allowed", a["cap"]) + value - old, 2)
                    if day == (a.get("day_index") or 1):
                        a["cap"] = value
            self.debounce(("cap", h, email, day), 0.6,
                          lambda h=h: self.send(h, "set", "cap", email, str(day), f"{value:g}"))

    def action_budget(self):
        if self.main_status():
            from perchd.admin import BudgetScreen
            self.push_screen(BudgetScreen())

    def action_accounts(self):
        from perchd.admin import AccountsScreen
        self.push_screen(AccountsScreen())

    def action_pause_all(self):
        st = self.main_status()
        if not st:
            return
        val = not st["config"].get("paused")
        for h in self.online():
            self.data[h]["status"]["config"]["paused"] = val
            self.send(h, "set", "paused", json.dumps(val))
        self.notify("autorun paused on all machines" if val else "autorun resumed on all machines")
        self.changed()

    def view_settings(self, cfg):
        """hosts.toml settings that take effect without a restart."""
        self.RECENT_DAYS = int(cfg["recent_days"])
        self.sync_cmd = cfg["sync_cmd"]  # shown when a move's target folder is missing on the other machine
        self.projects_dir = cfg["projects_dir"]  # default parent folder of a promoted inbox session

    def action_edit_config(self):
        """S: open config.toml and hosts.toml in $VISUAL/$EDITOR (nvim if unset), then reload them."""
        import subprocess
        from perchd import examples
        cdir = core.dirs()[0]
        cdir.mkdir(parents=True, exist_ok=True)
        files = [cdir / "config.toml", cdir / "hosts.toml"]
        for f, ex in zip(files, (examples.CONFIG, examples.HOSTS)):
            text = f.read_text() if f.exists() else ""
            new = examples.with_reference(text, ex)
            if new != text:
                f.write_text(new)
        argv = shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nvim")
        if os.path.basename(argv[0]) in ("nvim", "vim"):
            argv.append("-O")  # side by side
        try:
            with self.suspend():
                subprocess.run([*argv, *map(str, files)])
        except Exception as e:  # SuspendNotSupported (headless tests, some terminals)
            return self.notify(f"cannot open an editor here ({type(e).__name__}): edit {cdir}", severity="warning")
        try:
            cfg = load_hosts()
            core.load_config()
        except Exception as e:
            return self.notify(f"config has an error: {e}", severity="error", timeout=10)
        self.view_settings(cfg)
        if cfg["hosts"] != self.hosts or cfg["remote_cmd"] != self.remote_cmd or shlex.split(cfg["hc_cmd"]) != self.backend.cmd \
                or shlex.split(cfg["herdr_app_cmd"]) != self.backend.app_cmd or (not self.client_override and cfg["client"] != self.backend.client_setting):
            self.notify("hosts, remote_cmd, hc_cmd, herdr_app_cmd and client take effect when the hub is opened again")
        self.notify("config reloaded (config.toml is this machine's; s changes the settings on all machines)")
        self.action_refresh()

    def action_settings(self):
        if self.main_status():
            from perchd.admin import SettingsScreen
            self.push_screen(SettingsScreen())

    def set_host_setting(self, host, key, value):
        """Set a setting of one machine (debounced: - and + repeat)."""
        self.data[host]["status"]["config"][key] = value
        self.debounce((key, host), 0.6, lambda: self.send(host, "set", key, json.dumps(value)))
        self.changed()

    def set_setting(self, key, value):
        """Set one global setting on every online machine (the cap is account-wide)."""
        hosts = self.online()
        for h in hosts:
            self.data[h]["status"]["config"][key] = value
            self.send(h, "set", key, json.dumps(value))
        self.notify(f"{key} = {value} on {len(hosts)} machine(s)")
        self.changed()


PROCS = hc.PROCS  # perchd/ssh subprocesses share the backend's kill list


def source_stamp():
    """Names and mtimes of perchd's own source files: a resident hub compares it to see it is out of date."""
    from pathlib import Path
    files = []
    for p in sorted(Path(__file__).parent.rglob("*.py")):
        try:
            files.append((str(p), p.stat().st_mtime_ns))
        except OSError:
            pass
    return files


def run(popup=False, client=None, resident=False, window=False, park=False):
    """Start the hub; `popup` for a popup key (q closes, Enter closes after acting); `client` overrides hosts.toml.

    `resident`: popup semantics, but q and Enter after acting hide the hub (herdr app peek) instead of exiting.
    `window`: resident in its own foot window; hiding parks the window in Hyprland's special:perchd and
    `perchd show` brings it back (see window.py). `park`: hide it as soon as its window is found."""
    import os
    AutorunApp(popup, client, resident, window, park).run()
    hc.kill_all()
    sys.stdout.flush()
    os._exit(0)  # the terminal is restored; skip waiting for worker threads and interpreter teardown
