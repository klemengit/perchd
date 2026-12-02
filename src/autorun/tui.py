"""autorun hub: project folders on every machine, their live and past Claude sessions, and autorun.

A project is a folder on one machine: the git root of a terminal's cwd, or the
cwd itself. Live terminals are grouped by folder whatever hc-tui space they
sit in. Home lists folders with live terminals, folders with interactive
Claude sessions in the last 14 days, and remembered folders seen in that time
(state/hub.json); `H` shows the older and forgotten ones too.

Screens: Projects (home) > Project, and Projects > Budget / Accounts.
With hc-tui running, Enter acts on hc-tui's view: a live session is focused;
a past or new one opens as a new tab of the space holding most of the
folder's live terminals, else of the space it last opened in, else of a new
space named after the folder. Without hc-tui, the hub attaches in place. `--popup` is for an hc-tui popup key: a successful
Enter closes the hub. q closes it from any screen (except while typing in a text field), Esc only cancels,
and h / ← / Backspace go back.

Data comes from `autorun status/sessions` on each host (ssh or local) and from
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
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import DataTable, Input, Static

from autorun import backend as hc
from autorun import core, sessions
from autorun.theme import THEME
from autorun.ui import (AMBER, BLUE, CYAN, DIM, FG, LIVE_COLOR, LIVE_GLYPH, MAGENTA, RED, TEAL, Table, state_text,
                        InputScreen, KeyBar, LogScreen, ago, bar, crumb, live_text, tokens)


def load_hosts():
    """hosts.toml: hosts, remote autorun command and hc command."""
    p = core.dirs()[0] / "hosts.toml"
    cfg = tomllib.loads(p.read_text()) if p.exists() else {}
    return {"hosts": cfg.get("hosts", ["local"]), "remote_cmd": cfg.get("remote_cmd", "~/.local/bin/autorun"),
            "hc_cmd": cfg.get("hc_cmd", "hc")}


def plain(md):
    """Strip Markdown markup (emphasis, code fences, inline code, headings) for the preview."""
    import re
    md = re.sub(r"^```.*$\n?", "", md, flags=re.M)
    md = re.sub(r"^#{1,6}\s+", "", md, flags=re.M)
    md = re.sub(r"(\*\*|__)(.+?)\1", r"\2", md)
    return md.replace("`", "")


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def short_path(path, width):
    """`~` for the home directory, and an ellipsis on the left when it does not fit (the end says most)."""
    import os
    home = os.path.expanduser("~")
    if path == home or path.startswith(home + "/"):
        path = "~" + path[len(home):]
    return path if len(path) <= width else "…" + path[-(width - 1):]


def _ts(iso):
    """Epoch seconds of an ISO time (0 for None)."""
    return datetime.fromisoformat(iso).timestamp() if iso else 0.0


def folder_name(path):
    """Shown name of a project folder: its basename, or `~ (home)` for a home directory."""
    return "~ (home)" if hc.is_home(path) else path.rstrip("/").rsplit("/", 1)[-1] or path


def host_of(machine):
    """hosts.toml name of an hc machine: 'local' for this computer, else the machine name."""
    return machine or "local"


# ---------------------------------------------------------------- home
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
            t.append("today ", DIM).append_text(bar(a["spend_today"], a["cap"], bw))
            t.append(f" {a['spend_today']:.1f}/{a['cap']:g}%", FG)
            if a.get("day_index") and w >= 110:
                t.append(f" d{a['day_index']} {a.get('weekday', '')}", DIM)
            t.append("  ")
            if a["eligible"]:
                near = a["cap"] and a["spend_today"] >= 0.8 * a["cap"]
                t.append("near cap" if near else "ok", AMBER if near else TEAL)
            elif "cap" in (a["reason"] or ""):
                t.append("at cap", RED)
            else:
                t.append(a["reason"] or "not eligible", AMBER)
            t.append("\n")
        c = st["config"]
        t.append(" autorun ", DIM).append(f"{c['start_time']}–{c['end_time']}  ", FG)
        runs = [(h, app.data[h]["status"]["running"]) for h in app.online() if app.data[h]["status"].get("running")]
        if c.get("paused"):
            t.append("paused on all machines", AMBER)
        elif runs:
            h, r = runs[0]
            t.append("● ", BLUE).append(f"running {r.get('project')} on ", FG).append(h, CYAN)
            t.append(f" for {ago(r.get('started'))}", DIM)
        elif st["window"]["inside"]:
            t.append("in window", TEAL).append(f" · next: {st['decision']['reason']}", DIM)
        else:
            m = st["window"]["opens_in_min"]
            t.append("idle", FG).append(f" · starts in {m // 60}h {m % 60}m", DIM)
        no_timer = [h for h in app.online() if app.data[h]["status"].get("timer") is False
                    and any(p["enabled"] and p.get("marked", True) for p in app.data[h]["status"]["projects"])]
        if no_timer:
            t.append(" · ", DIM).append(f"no timer on {', '.join(no_timer)}: autorun projects there never run", AMBER)
        for h, why in app.host_problems():
            t.append("\n ").append(f"{h}: {why}", DIM)
        return t


class HomeScreen(Screen):
    """Project folders on all machines, waiting-for-you first; recent closed ones dimmed below."""

    BINDINGS = [
        Binding("enter", "open", "open", priority=True), Binding("slash", "filter", "filter", key_display="/"),
        Binding("m", "app.mark", "mark"), Binding("x", "forget", "forget"), Binding("H", "hidden", "hidden"),
        Binding("o", "only_closed", "only closed"), Binding("e", "app.project_form", "edit"),
        Binding("j", "cursor(1)", show=False), Binding("k", "cursor(-1)", show=False),
        Binding("l,right", "open", show=False),
        Binding("minus", "app.prio(-5)", "prio"), Binding("plus,equals_sign", "app.prio(5)", "", show=False),
        Binding("r", "app.run_now", "run"), Binding("b", "app.budget", "budget"), Binding("c", "app.accounts", "accounts"),
        Binding("s", "app.settings", "settings"),
        Binding("space", "app.toggle_project", "pause", show=False), Binding("u", "app.unblock", "unblock", show=False),
        Binding("A", "app.cycle_account", "account", show=False), Binding("L", "app.show_log", "log", show=False),
        Binding("p", "app.pause_all", "pause all", show=False),
        Binding("R", "app.refresh", "refresh", show=False), Binding("escape", "escape", show=False),
        *(Binding(str(i), f"machine({i})", show=False) for i in range(10)),
    ]

    @property
    def KEYS(self):
        """Only the keys that apply to the cursor row and the current view."""
        sp = self.space()
        _, p = self.app.marked(sp) if sp else (None, None)
        k = [("j k", "move"), ("l ⏎", "open")] if sp else []
        k += [("/", "filter"), ("o", "all" if self.only_closed else "only closed")]
        if len(self.app.hosts) > 1:
            k.append((f"0-{min(9, len(self.app.hosts))}", "machine"))
        if self.query_text or self.query_one("#filter").display:
            k.append(("esc", "cancel filter"))
        if sp:
            k.append(("m", "unmark" if p else "mark for autorun"))
            if not self.app.live.get(sp["key"]):
                k.append(("x", "forget"))
        if self.hidden or self.show_all:
            k.append(("H", "recent only" if self.show_all else "show hidden"))
        if p:
            k += [("- +", "prio"), ("spc", "pause"), ("r", "run"), ("e", "edit")]
            if p.get("blocked"):
                k.append(("u", "unblock"))
            k += [("A", "account"), ("L", "log")]
        return k + [("b", "budget"), ("c", "accounts"), ("s", "settings"), ("p", "pause all"), ("q", "close")]

    rows: list = []
    query_text = ""
    show_all = False
    only_closed = False
    machine = None  # hosts.toml name shown alone (number keys, or @name in the filter), None = all
    hidden = 0

    def compose(self) -> ComposeResult:
        yield Static(id="crumb", classes="top")
        yield Overview(id="overview")
        yield Table(id="projects")
        yield Input(placeholder="filter by name or path, @machine (esc clears)", id="filter")
        yield KeyBar()

    def on_mount(self):
        self.rows: list[str] = []
        self.query_one("#filter").display = False
        self.query_one(DataTable).border_title = "projects (folders)"
        try:  # the last machine filter, kept across popup openings
            m = json.loads(core.state("hub_view.json").read_text()).get("machine")
            self.machine = m if m in self.app.hosts else None
        except (OSError, ValueError, AttributeError):
            pass
        self.width_ = 0
        self.refresh_view()
        self.query_one(DataTable).focus()

    def on_resize(self, ev):
        self.refresh_view()

    def on_screen_resume(self):
        self.refresh_view()

    def columns(self, width):
        """(key, title, width) with the name and path columns taking the spare room."""
        fixed = [("machine", "machine", 8), ("live", "live", 18), ("seen", "seen", 7), ("today", "today", 6),
                 ("prio", "priority", 11), ("autorun", "autorun", 8)]
        spare = width - 4 - sum(w + 2 for _, _, w in fixed) - 4 - 3   # 3: the row-label accent column
        name = max(12, min(24, spare // 2))
        return [("name", "project", name), ("path", "path", max(10, spare - name))] + fixed

    def refresh_view(self):
        app = self.app
        n_on = sum(1 for h in app.hosts if app.data[h]["ok"])
        upd = f"updated {int(time.time() - app.updated)}s ago" if app.updated else "loading"
        self.query_one("#crumb", Static).update(crumb("projects", right=f"{n_on}/{len(app.hosts)} autorun hosts · {upd}"))
        self.query_one(Overview).refresh(layout=True)
        t = self.query_one(DataTable)
        cols = self.columns(self.size.width)
        if self.width_ != (cols[0][2], cols[1][2]):
            t.clear(columns=True)
            for k, title, w in cols:
                t.add_column(title, key=k, width=w)
            self.width_ = (cols[0][2], cols[1][2])
        keep = self.rows[t.cursor_row] if 0 <= t.cursor_row < len(self.rows) else None
        t.clear()
        self.rows = []
        words = self.query_text.lower().split()
        at = [w[1:] for w in words if w.startswith("@") and len(w) > 1]
        q = " ".join(w for w in words if not w.startswith("@"))
        machines = [h for h in app.hosts if any(h.lower().startswith(a) for a in at)] if at else None
        if self.machine and not at:
            machines = [self.machine]
        hidden = 0
        for sp in app.folder_rows():
            if not sp["visible"] and not self.show_all:
                hidden += 1
                continue
            live = sp.get("agents") is not None
            if self.only_closed and live:
                continue
            if machines is not None and host_of(sp["machine"]) not in machines:
                continue
            if q and q not in sp["name"].lower() and q not in sp["path"].lower():
                continue
            h, p = app.marked(sp)
            s = app.summ.get(h, {}).get(p["name"], {}) if p else {}
            dim = None if live else DIM
            st = (p["state"] if app.data[h]["ok"] is not False else "offline") if p else None
            gone = "forgotten" if sp.get("forgotten") else "closed"
            cells = [Text(sp["name"], dim or FG), Text(short_path(sp["path"], cols[1][2]), DIM),
                     Text(sp["machine"] or "local", dim or CYAN),
                     (live_text(sp["agents"]) if sp["agents"] else Text("shell only", DIM)) if live else Text(gone, DIM),
                     Text("now" if live else ago(sp.get("seen")), DIM),
                     Text(tokens(s.get("tokens_today")), dim or FG) if p else Text(""),
                     (bar(p["priority"], 100, 6, color=MAGENTA).append(f" {p['priority']:>3}", FG)
                      if p and p["enabled"] else Text("")),
                     state_text(st) if st else Text("")]
            t.add_row(*cells)
            self.rows.append(sp["key"])
        if keep in self.rows:
            t.move_cursor(row=self.rows.index(keep))
        self.hidden = hidden
        extra = ([", ".join(machines) or "no machine"] if machines is not None else []) + \
            (["closed only"] if self.only_closed else [])
        t.border_title = " · ".join(["projects", *extra]) if extra else "projects (folders)"
        t.border_subtitle = (f"filter: {self.query_text}" if self.query_text else
                             "no project folders yet" if not self.rows else
                             f"{hidden} older or forgotten hidden (H shows them)" if hidden else "")
        self.query_one(KeyBar).refresh(layout=True)

    def on_data_table_row_highlighted(self, ev):
        self.query_one(KeyBar).refresh(layout=True)

    def space(self):
        t = self.query_one(DataTable)
        return self.app.mem["folders"].get(self.rows[t.cursor_row]) if 0 <= t.cursor_row < len(self.rows) else None

    def action_cursor(self, d):
        t = self.query_one(DataTable)
        t.action_cursor_down() if d > 0 else t.action_cursor_up()

    def action_hidden(self):
        if not (self.hidden or self.show_all):
            return self.app.notify("nothing is hidden")
        self.show_all = not self.show_all
        self.refresh_view()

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

    def action_only_closed(self):
        """o: show only folders without a live terminal (combines with the text filter)."""
        self.only_closed = not self.only_closed
        self.refresh_view()

    def current(self):
        """(host, autorun project) of the cursor row, (None, None) when it is not marked."""
        sp = self.space()
        return self.app.marked(sp) if sp else (None, None)

    def action_open(self):
        if self.query_one("#filter").has_focus:
            return self.query_one(DataTable).focus()
        sp = self.space()
        if sp:
            self.app.push_screen(ProjectScreen(sp["key"]))

    def action_filter(self):
        f = self.query_one("#filter", Input)
        f.display = True
        f.focus()

    def on_input_changed(self, ev: Input.Changed):
        self.query_text = ev.value.strip()
        self.refresh_view()

    def action_escape(self):
        if self.query_text or self.query_one("#filter").display:
            f = self.query_one("#filter", Input)
            f.value, f.display, self.query_text = "", False, ""
            self.query_one(DataTable).focus()
            self.refresh_view()

    def action_forget(self):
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


# ---------------------------------------------------------------- project
class ProjectScreen(Screen):
    """One project folder: live sessions, recent past sessions, a preview and, when marked, the autorun strip."""

    BINDINGS = [
        Binding("enter", "jump", "jump", priority=True),
        Binding("j", "cursor(1)", show=False), Binding("k", "cursor(-1)", show=False),
        Binding("l,right", "jump", show=False), Binding("h,left", "back", show=False),
        Binding("n", "new", "new session"), Binding("K", "kill", "kill"), Binding("N", "note", "note"),
        Binding("M", "move", "move"),
        Binding("m", "app.mark", "mark"), Binding("r", "app.run_now", "autorun now"),
        Binding("minus", "app.prio(-5)", "prio"), Binding("plus,equals_sign", "app.prio(5)", "", show=False),
        Binding("space", "app.toggle_project", "pause"), Binding("u", "app.unblock", "unblock"),
        Binding("e", "app.project_form", "edit"), Binding("L", "app.show_log", "last run"),
        Binding("A", "app.cycle_account", "account", show=False), Binding("R", "reload", "refresh", show=False),
    ]

    @property
    def KEYS(self):
        """Only the keys that apply to the selected row and this project."""
        r = self.selected()
        p = self.current()[1]
        k = [("j k", "move"), ("l ⏎", "open")] if r else []
        k += [("h ⌫", "back"), ("n", "new session")]
        if r and "live" in r and r["live"]["state"] == "idle":
            k.append(("K", "kill"))
        if r:
            k += [("N", "note"), ("M", "move to folder")]
        k.append(("m", "unmark" if p else "mark for autorun"))
        if p:
            k += [("r", "autorun now"), ("- +", "prio"), ("spc", "pause")]
            if p.get("blocked"):
                k.append(("u", "unblock"))
            k += [("e", "edit"), ("A", "account"), ("L", "last run")]
        return k + [("q", "close")]

    def __init__(self, key):
        super().__init__()
        self.key = key
        self.rows: list[dict] = []
        self.previews: dict = {}

    def compose(self) -> ComposeResult:
        yield Static(id="crumb", classes="top")
        yield Static(id="head")
        yield Table(id="sessions")
        with VerticalScroll(id="preview"):
            yield Static(id="previewtext")
        yield Static(id="strip")
        yield KeyBar()

    def on_mount(self):
        t = self.query_one(DataTable)
        t.border_title = "sessions"
        what = max(30, min(90, self.app.size.width - 7 - 2 * 5 - (9 + 8 + 7 + 4)))
        for k, title, w in (("state", "state", 9), ("when", "when", 8), ("what", "session", what),
                            ("tokens", "tokens", 7), ("acct", "acct", 4)):
            t.add_column(title, key=k, width=w)
        self.query_one("#preview").border_title = "preview"
        self.refresh_view()
        t.focus()
        self.load()

    def on_screen_resume(self):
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
        h = host_of(sp["machine"])
        t = self.query_one(DataTable)
        if h not in self.app.hosts or self.app.data[h]["ok"] is False:
            self.app.past[self.key] = []
            why = dict(self.app.host_problems()).get(h, "not in hosts.toml")
            t.border_subtitle = f"past sessions on {h}: {why}"
            return self.refresh_view()
        t.border_subtitle = ""
        ok, out = await self.app.call(h, "sessions", "--json", sp["path"], timeout=60)
        if ok:
            try:
                self.app.past[self.key] = json.loads(out)
            except ValueError:
                pass
        else:
            self.app.notify(f"sessions on {h}: {out.strip()[-160:]}", severity="error")
        self.refresh_view()

    def action_reload(self):
        self.app.action_refresh()
        self.load()

    def action_back(self):
        self.app.pop_screen()

    def action_cursor(self, d):
        t = self.query_one(DataTable)
        t.action_cursor_down() if d > 0 else t.action_cursor_up()

    def refresh_view(self):
        sp = self.sp
        if not sp:
            return
        h, p = self.current()
        self.query_one("#crumb", Static).update(crumb("projects", sp["name"]))
        live = self.app.live.get(self.key)
        past = self.app.past.get(self.key)
        sep = " · "
        head = Text().append("path ", DIM).append(sp["path"], f"bold {FG}")
        head.append(sep, DIM).append("machine ", DIM).append(sp["machine"] or "local", BLUE)
        if not live:
            seen = max(filter(None, (sp.get("last_seen"), sp.get("last_activity"))), default=None)
            head.append(sep, DIM).append(f"no live terminals, last active {ago(seen)} ago", AMBER)
        if p:
            acc = str(p.get("account", "auto"))
            summ = self.app.summ.get(h, {}).get(p["name"], {})
            head.append(sep, DIM).append("account ", DIM).append(self.app.acc_label(acc), CYAN)
            head.append(sep, DIM).append("roadmap ", DIM)
            if p["total"]:
                head.append_text(bar(p["done"], p["total"], 8, color=BLUE)).append(f" {p['done']}/{p['total']}", FG)
            else:
                head.append("-", DIM)
            head.append(sep, DIM).append("tokens today ", DIM).append(tokens(summ.get("tokens_today")), FG)
            if p.get("blocked"):
                head.append("\nBLOCKED ", f"bold {RED}").append(p["blocked"], FG).append("   (u unblocks)", DIM)
        self.query_one("#head", Static).update(head)

        notes = self.app.mem["notes"]
        t = self.query_one(DataTable)
        keep = self.rows[t.cursor_row]["key"] if 0 <= t.cursor_row < len(self.rows) else None
        t.clear()
        self.rows = []
        agents = list((live or {}).get("agents", []))
        live_ids = {a["session_id"] for a in agents if a.get("session_id")}
        everywhere = self.app.live_sessions()  # a past session live in another folder's terminal is that live row
        for s in past or []:
            if s["id"] not in live_ids and s["id"] in everywhere:
                agents.append(everywhere[s["id"]])
                live_ids.add(s["id"])
        for a in agents:
            what = Text(a.get("title") or a["agent"], FG).append(f"  {a['target']}", CYAN)
            if notes.get(a.get("session_id")):
                what.append(f"  {notes[a['session_id']]}", DIM)
            if a.get("turn"):
                what.append(f"  turn {a['turn']}", DIM)
            t.add_row(Text(f"{LIVE_GLYPH[a['state']]} ", LIVE_COLOR[a["state"]]).append(a["state"], FG),
                      Text("now", DIM), what, Text("-", DIM), Text(""))
            self.rows.append({"key": "live:" + a["target"], "live": a})
        for s in past or []:
            if s["id"] in live_ids:
                continue
            what = Text(s.get("title") or s["prompt"], FG)  # the first prompt is in the preview
            if notes.get(s["id"]):
                what.append(f"  {notes[s['id']]}", DIM)
            t.add_row(Text("  past", DIM), Text(ago(s["last_activity"]), DIM), what, Text(tokens(s["tokens"]), FG),
                      Text(self.acc_short(s.get("account")), CYAN if s.get("account") else DIM))
            self.rows.append({"key": "past:" + s["id"], "past": s})
        if past is None:
            t.add_row(Text("  ...", DIM), "", Text("loading past sessions", DIM), "", "")
        elif not self.rows:
            t.add_row("", "", Text("no sessions yet: n starts one", DIM), "", "")
        keys = [r["key"] for r in self.rows]
        if keep in keys:
            t.move_cursor(row=keys.index(keep))
        self.render_strip(h, p)
        self.show_preview()
        self.query_one(KeyBar).refresh(layout=True)

    def render_strip(self, h, p):
        t = Text().append(" autorun ", f"bold {MAGENTA}").append(" ")
        if not p:
            t.append("off for this project", DIM).append(" · ", DIM).append("m marks it for autorun", DIM)
            return self.query_one("#strip", Static).update(t)
        st = self.app.data[h]["status"]
        if not p["enabled"]:
            t.append("disabled", DIM).append(" · ", DIM).append("e turns it on, r runs it once", DIM)
        else:
            t.append_text(bar(p["priority"], 100, 8, color=MAGENTA)).append(f" {p['priority']}  ", FG)
            t.append_text(state_text(p["state"]))
            d = st.get("decision", {})
            t.append(" · next: ", DIM).append(d.get("reason", "-") if d.get("project") in (None, p["name"]) else
                                             f"{d.get('project')} first", FG)
        lr = p.get("last_run")
        if lr:
            ok = lr["exit"] == 0
            t.append("   last run ", DIM).append(f"{ago(lr['end'])} ago ", DIM).append("✓ " if ok else "✕ ", TEAL if ok else RED)
            t.append((lr.get("summary") or "").replace("\n", " "), DIM)
        self.query_one("#strip", Static).update(t)

    def selected(self):
        t = self.query_one(DataTable)
        return self.rows[t.cursor_row] if 0 <= t.cursor_row < len(self.rows) else None

    def on_data_table_row_highlighted(self, ev):
        self.show_preview()
        self.query_one(KeyBar).refresh(layout=True)

    def show_preview(self):
        r = self.selected()
        box = self.query_one("#previewtext", Static)
        pv = self.query_one("#preview")
        if not r:
            pv.border_title = "preview"
            return box.update(Text("select a session", DIM))
        if r["key"] in self.previews:
            box.update(self.previews[r["key"]])
            self.call_after_refresh(pv.scroll_end, animate=False)
        else:
            box.update(Text("loading...", DIM))
        pv.border_title = ("live: last 20 lines" if "live" in r else
                           f"transcript {r['past']['id'][:8]}  ·  {tokens(r['past']['tokens'])} tokens, "
                           f"{tokens(r['past']['cache_read'])} cache reads, {r['past']['messages']} replies")
        self.fetch_preview(r)

    @work(exclusive=True, group="preview")
    async def fetch_preview(self, r):
        await asyncio.sleep(0.15)  # debounce cursor movement
        try:
            if "live" in r:
                text = await self.app.backend.read(r["live"]["target"], 20)
                out = Text(text.rstrip() or "(empty)")
            else:
                ok, raw = await self.app.call(host_of(self.sp["machine"]), "sessions", "--json", "--preview",
                                              r["past"]["file"], timeout=30)
                out = Text()
                for role, msg in (json.loads(raw) if ok else []):
                    out.append("you  " if role == "user" else "claude  ", f"bold {AMBER if role == 'user' else CYAN}")
                    m = plain(msg.strip())
                    out.append(("..." + m[-2000:] if len(m) > 2000 else m) + "\n\n", FG)
                if not ok:
                    out = Text(raw.strip()[-300:], RED)
        except hc.BackendError as e:
            out = Text(str(e), RED)
        self.previews[r["key"]] = out
        if self.selected() is r:
            self.query_one("#previewtext", Static).update(out)
            self.call_after_refresh(self.query_one("#preview").scroll_end, animate=False)

    def acc_short(self, number):
        """Account column of a past session: its alias or email initial part (cswap numbers differ per machine)."""
        e = self.app.acc_email(host_of(self.sp["machine"]), number) if number else None
        return (self.app.acc_label(e) if e else f"#{number}" if number else "-")[:4]

    def command(self, resume=None):
        """argv that starts (or resumes) claude for this folder.

        A transcript stored in a cswap profile is resumed under that account;
        otherwise the autorun project's account when the folder is marked, or
        plain claude. `--share-history` makes the profile use
        ~/.claude/projects, so a session is found whichever account wrote it.
        """
        h, p = self.current()
        acc = (resume or {}).get("profile_account")  # a cswap profile number on the folder's machine
        if not acc and p and str(p.get("account")) != "auto":
            acc = self.app.acc_number(h, str(p["account"]))  # the pinned email -> this machine's number
            if acc is None:
                self.app.notify(f"account {p['account']} is not on {h}; starting plain claude", severity="warning")
        args = ["--resume", resume["id"]] if resume else []
        if acc:
            return ["cswap", "run", acc, "--share-history", *(["--", *args] if args else [])]
        return ["claude", *args]

    def action_jump(self):
        r = self.selected()
        if r:
            self.app.jump(self.key, r.get("live"), None if "live" in r else self.command(r["past"]))

    def action_new(self):
        self.app.jump(self.key, None, self.command())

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
        if not r:
            return
        sid = (r or {}).get("live", {}).get("session_id") if r and "live" in r else (r or {}).get("past", {}).get("id")
        if not sid:
            return self.app.notify("this session has no Claude session id yet", severity="warning")
        notes = self.app.mem["notes"]

        def done(text):
            if text is None:
                return
            if text:
                notes[sid] = text
            else:
                notes.pop(sid, None)
            self.app.save_mem()
            self.refresh_view()
        self.app.push_screen(InputScreen("Note", "one line, shown after the title (empty removes it)",
                                         notes.get(sid, "")), done)

    def action_move(self):
        """M: move the selected session to another project folder on the same machine."""
        r = self.selected()
        if not r:
            return
        live = r.get("live")
        sid = live.get("session_id") if live else r["past"]["id"]
        if not sid:
            return self.app.notify("this session has no Claude session id yet", severity="warning")
        if live and live["state"] != "idle":
            return self.app.notify(f"{live['target']} is {live['state']}; a live session moves only when idle",
                                   severity="warning")
        sp = self.sp
        others = [f for f in self.app.mem["folders"].values()
                  if f["machine"] == sp["machine"] and f["key"] != self.key]
        resume = {"id": sid, "profile_account": (r.get("past") or {}).get("profile_account")}

        def picked(target):
            if not target:
                return
            name = folder_name(target)
            what = (f"end {live['target']}, move its session to {name} and resume it there?" if live
                    else f"move session {sid[:8]} to {name}?")
            self.app.ask(what, lambda: self.app.move_session(
                self.key, sid, target, live, lambda acc: self.command({**resume, "profile_account": acc})))
        self.app.push_screen(FolderPicker(others, sp["machine"]), picked)


class FolderPicker(ModalScreen):
    """Pick a project folder (filter as you type), or type a path starting with / or ~."""

    BINDINGS = [Binding("escape", "cancel", show=False), Binding("down", "down", show=False),
                Binding("up", "up", show=False),
                # letters type into the field; they navigate only when the list has focus (Tab)
                Binding("j", "down", show=False), Binding("k", "up", show=False),
                Binding("l,right", "pick", show=False), Binding("h,left", "cancel", show=False)]

    def __init__(self, folders, machine):
        super().__init__()
        self.folders = sorted(folders, key=lambda f: f["name"].lower())
        self.machine = machine

    def compose(self) -> ComposeResult:
        from textual.containers import Vertical
        from textual.widgets import OptionList
        with Vertical(classes="dialog", id="picker"):
            yield Static(Text("type to filter, or a path (/... or ~/...); ↑↓ choose, Enter moves; "
                              "Tab to the list for j k l h", DIM))
            yield Input(placeholder="folder", id="pick")
            yield OptionList(id="choices")

    def on_mount(self):
        self.query_one("#picker").border_title = f"Move session to (on {self.machine or 'local'})"
        self.fill("")
        self.query_one(Input).focus()

    def fill(self, q):
        from textual.widgets import OptionList
        ol = self.query_one(OptionList)
        ol.clear_options()
        q = q.lower()
        self.shown = [f for f in self.folders if not q or q in f["name"].lower() or q in f["path"].lower()]
        for f in self.shown:
            ol.add_option(Text(f["name"], f"bold {FG}").append(f"  {short_path(f['path'], 60)}", DIM))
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
        if v.startswith(("/", "~")):
            return self.dismiss(v.rstrip("/") or "/")
        i = self.query_one(OptionList).highlighted
        if self.shown and i is not None:
            self.dismiss(self.shown[i]["path"])

    def action_pick(self):
        from textual.widgets import OptionList
        i = self.query_one(OptionList).highlighted
        if self.shown and i is not None:
            self.dismiss(self.shown[i]["path"])

    def on_option_list_option_selected(self, ev):
        self.dismiss(self.shown[ev.option_index]["path"])

    def action_cancel(self):
        self.dismiss(None)


# ---------------------------------------------------------------- app
class AutorunApp(App):
    """The autorun hub."""

    TITLE = "autorun"
    ENABLE_COMMAND_PALETTE = False
    SSH_OPTS = ["-o", "ControlMaster=auto", "-o", "ControlPath=~/.ssh/cm-autorun-%r@%h:%p",
                "-o", "ControlPersist=10m", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
    BINDINGS = [Binding("y", "answer(True)", show=False, priority=True),
                Binding("n,escape", "answer(False)", show=False, priority=True),
                Binding("q", "close", show=False, priority=True), Binding("backspace", "back", show=False)]
    asking = None  # (question, on_yes) while an inline y/n prompt shows in the key bar
    CSS = """
    /* Tokyo Night: palette in theme.py, as $tn-* variables. Explicit backgrounds everywhere,
       so nothing shows through in an hc-tui popup. */
    Screen { background: $tn-bg; color: $tn-fg; }
    ModalScreen { background: $tn-bg-dark 60%; }
    .top { height: 1; background: $tn-bg-dark; }
    #overview { height: auto; max-height: 7; background: $tn-bg; padding: 0 0 0 0; }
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
    #head { height: auto; padding: 0 1; background: $tn-bg; }
    #sessions { height: 2fr; }
    #preview { height: 3fr; border: round $tn-border; padding: 0 1; background: $tn-bg;
        border-title-color: $tn-blue; }
    #strip { height: 1; background: $tn-bg-dark; text-wrap: nowrap; text-overflow: ellipsis; }
    #hint { height: 1; }
    LogScreen, SettingsScreen, ProjectForm, InputScreen, PickHostScreen, FolderPicker { align: center middle; }
    #picker { width: 90; height: 24; }
    #choices { height: 1fr; background: $tn-bg; border: none; }
    #logbox { width: 90%; height: 85%; border: round $tn-border; background: $tn-bg; padding: 0 1;
        border-title-color: $tn-blue; }
    .form { grid-size: 2; grid-columns: 18 40; grid-rows: 3; width: 64; height: auto;
        border: round $tn-border; background: $tn-bg; padding: 0 2; border-title-color: $tn-blue;
        border-subtitle-color: $tn-comment; }
    .form Label { padding: 1 0; color: $tn-fg-dark; }
    .error { color: $tn-red; column-span: 2; height: 1; padding: 0; }
    .dialog { width: 64; height: auto; border: round $tn-border; background: $tn-bg; padding: 1 2;
        border-title-color: $tn-blue; }
    .dialog .msg { margin-bottom: 1; }
    .buttons { height: auto; align: right middle; }
    .buttons Button { margin-left: 2; }
    .span { column-span: 2; }
    Input { background: $tn-bg-highlight; border: tall $tn-bg-highlight; color: $tn-fg; }
    Input:focus { border: tall $tn-blue; }
    #filter { margin: 0 1; }
    Toast { background: $tn-bg-highlight; color: $tn-fg; padding: 0 1; }
    Toast.-information { border-left: outer $tn-blue; }
    Toast.-warning { border-left: outer $tn-yellow; }
    Toast.-error { border-left: outer $tn-red; }
    Toast .toast--title { color: $tn-fg-dark; }
    #budgets { height: auto; background: $tn-bg; }
    BudgetPanel { border: round $tn-border; padding: 1 1; width: 1fr; height: 14; background: $tn-bg;
        border-title-color: $tn-blue; border-title-style: none; }
    BudgetPanel:focus { border: round $tn-blue; }
    """

    def __init__(self, popup=False):
        super().__init__()
        self.register_theme(THEME)
        self.theme = THEME.name
        self.popup = popup
        cfg = load_hosts()
        self.hosts, self.remote_cmd = cfg["hosts"], cfg["remote_cmd"]
        self.backend = hc.HcBackend(cfg["hc_cmd"])
        self.data = {h: {"status": None, "ok": None, "error": None} for h in self.hosts}
        self.summ: dict = {}      # host -> {project: {tokens_today, last_activity, sessions}}
        self.live: dict = {}      # folder key -> live folder (from hc)
        self.spaces: set = set()  # (machine, raw space) with live terminals
        self.past: dict = {}      # folder key -> [past sessions]
        self.roots: dict = {}     # (machine or "", path) -> git root on that machine
        self.want_roots: set = set()  # (machine, path) of remote paths not resolved yet
        self.roots_retry: dict = {}   # machine -> time before which a failed `autorun roots` is not retried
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
        return {"folders": folders, "notes": m.get("notes", {}), "migrated": "spaces" in m}

    def save_mem(self):
        p = core.state("hub.json")
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"folders": self.mem["folders"], "notes": self.mem["notes"]}, indent=1))
        tmp.replace(p)

    def root_of(self, machine, cwd):
        """Project folder of a cwd: its git root on its own machine (cached per machine and path).

        A remote path not resolved yet is returned as it is and queued for
        `resolve_roots` (one `autorun roots` call per machine).
        """
        k = (machine or "", cwd)
        if k not in self.roots:
            if machine:
                self.want_roots.add((machine, cwd))
                return cwd
            self.roots[k] = sessions.git_root(cwd) if os.path.isdir(cwd) else cwd
        return self.roots[k]

    async def resolve_roots(self):
        """Ask each machine for the git roots of its queued paths (`autorun roots --json`, batched)."""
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
            if not ok:  # an older autorun there: paths stay as they are; try again in 5 minutes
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
        key = hc.folder_key(machine, path)
        f = self.mem["folders"].setdefault(key, {"key": key, "machine": machine, "path": path})
        f["name"] = folder_name(path)
        return f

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
        """Record folders with recent interactive Claude sessions on a host (from `autorun sessions --recent`)."""
        machine = None if host == "local" else host
        for r in rows:
            f = self.entry(machine, r["path"])
            f["last_activity"] = r["last_activity"]
        self.save_mem()

    def folder_rows(self):
        """Remembered folders with live state and `visible`; live waiting first, then working, idle, closed by last activity.

        Visible: live, or active in the last RECENT_DAYS days and not
        forgotten since. A home folder only with a Claude session there (live,
        or a recent transcript), since shells start in ~.
        """
        out = []
        cutoff = datetime.now(timezone.utc).timestamp() - self.RECENT_DAYS * 86400
        for key, f in self.mem["folders"].items():
            live = self.live.get(key)
            seen = max(filter(None, (f.get("last_seen"), f.get("last_activity"))), default=None, key=_ts)
            if live:
                vis = bool(live["agents"]) or not hc.is_home(f["path"]) or bool(f.get("last_activity"))
            else:
                vis = (_ts(seen) >= cutoff and not (f.get("forgotten") and _ts(f["forgotten"]) >= _ts(seen))
                       and (bool(f.get("last_activity")) or not hc.is_home(f["path"])))
            out.append({**f, "seen": seen, "visible": vis, "agents": live["agents"] if live else None,
                        "forgotten": None if live or vis else f.get("forgotten")})

        def rank(s):
            ag = s["agents"]
            if ag is None:
                return (4, -_ts(s["seen"]), s["name"])
            st = {a["state"] for a in ag}
            return (0 if "waiting" in st else 1 if "working" in st else 2 if ag else 3, 0, s["name"].lower())
        return sorted(out, key=rank)

    def marked(self, sp):
        """(host, autorun project) registered for this space's path on its machine, or (None, None)."""
        if not sp:
            return None, None
        h = host_of(sp["machine"])
        st = self.data.get(h, {}).get("status")
        p = next((x for x in (st or {}).get("projects", []) if x["path"] == sp["path"]
                  and x.get("marked", True)), None)
        return (h, p) if p else (None, None)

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
        except (OSError, ValueError, AttributeError):
            pass
        self.push_screen(HomeScreen())
        self.set_interval(20, self.action_refresh)
        self.call_after_refresh(self.action_refresh)

    # ------------------------------------------------------------ keys in every screen
    def check_action(self, action, parameters):
        """q closes the hub from anywhere, except while typing in a text field (there it types a q)."""
        if action == "close":
            return not isinstance(self.focused, Input)
        if action == "answer":
            return self.asking is not None
        if action == "back":
            return len(self.screen_stack) > 2 and not isinstance(self.screen, ModalScreen)
        return True

    def action_close(self):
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

    def ask(self, question, on_yes):
        """Inline y/n question in the key bar (instead of a dialog); y runs on_yes, n or Esc drops it."""
        self.asking = (question, on_yes)
        self._keybar()

    def action_answer(self, yes):
        q, fn = self.asking
        self.asking = None
        self._keybar()
        if yes:
            fn()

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
            self.screen.refresh_view()

    # ------------------------------------------------------------ remote calls
    def cmd(self, host, *args):
        if host == "local":
            return [sys.executable, "-m", "autorun", *args]
        return ["ssh", *self.SSH_OPTS, host, f"{self.remote_cmd} {shlex.join(args)}"]

    async def call(self, host, *args, timeout=15, stdin=None):
        """Run `autorun ARGS` on a host; return (ok, stdout or error text)."""
        p = None
        try:
            p = await asyncio.create_subprocess_exec(
                *self.cmd(host, *args), stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            PROCS.add(p)
            out, err = await asyncio.wait_for(p.communicate(stdin), timeout)
            return p.returncode == 0, (out if p.returncode == 0 else err or out).decode()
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
        """[(host, one-line reason)] for hosts whose autorun did not answer."""
        out = []
        for h in self.hosts:
            d = self.data[h]
            if d["ok"] is not False:
                continue
            e = (d.get("error") or "").lower()
            if "not found" in e or "no such file" in e or "exit status 127" in e:
                out.append((h, f"autorun not installed — run autorun deploy {h}"))
            elif "timeout" in e or "could not resolve" in e or "connection" in e or "permission denied" in e:
                out.append((h, f"unreachable ({(d.get('error') or '').splitlines()[-1][:60]})"))
            else:
                out.append((h, f"autorun failed: {(d.get('error') or 'no answer').splitlines()[-1][:80]}"))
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

    async def fetch_live(self):
        """Live project folders with their agents, on every machine, from one hc connection."""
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
        folders = hc.folders_of(snap, self.root_of)
        self.live = {f["key"]: f for f in folders}
        self.spaces = hc.live_spaces(snap)
        self.remember(folders)
        self.changed()

    async def fetch_recent(self, host):
        ok, out = await self.call(host, "sessions", "--recent", str(self.RECENT_DAYS), "--json", timeout=60)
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
        self.run_worker(self._refresh(), group="fetch", exclusive=True)

    async def _refresh(self):
        await asyncio.gather(self.fetch_live(), *(self.fetch(h) for h in self.hosts))
        self.updated = time.time()
        self.changed()
        self.save_cache()
        await asyncio.gather(*(self.fetch_summary(h) for h in self.online()),
                             *(self.fetch_recent(h) for h in self.online()))
        self.save_cache()

    def save_cache(self):
        cache = {"status": {h: d["status"] for h, d in self.data.items() if d["status"]},
                 "summ": self.summ, "folders": self.live, "spaces": sorted(self.spaces, key=str),
                 "roots": [[m, p, r] for (m, p), r in self.roots.items() if m]}
        core.state("tui_cache.json").write_text(json.dumps(cache))

    def send(self, host, *args, then=None):
        """Fire an autorun command; report a failure as a notification."""
        async def go():
            ok, out = await self.call(host, *args)
            if not ok:
                self.notify(f"{host}: {out.strip()[:200] or 'failed'}", severity="error")
            elif then:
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

    def jump(self, key, live=None, argv=None):
        """Show a session in hc-tui, or attach in place when no hc-tui runs.

        With hc-tui: a live session is focused (its space and tab); a new or
        resumed one opens as a new tab (see target_space) or in a new space
        named after the folder. In popup mode the hub then exits so the popup
        closes.
        """
        f = self.mem["folders"][key]
        if argv and "--resume" in argv:  # never resume a session that is live somewhere: show that one
            sid = argv[argv.index("--resume") + 1]
            if a := self.live_sessions().get(sid):
                live, argv = a, None

        async def go():
            b = self.backend
            try:
                if not (self.popup or b.hc_tui_running()):
                    addr = live["target"] if live else await b.open(f["machine"], f["path"], argv)
                    return self.attach(addr)
                if live:
                    await b.focus(live["target"])
                    msg = f"focused {live['target']} in hc-tui"
                elif space := self.target_space(key):
                    addr = await b.open_tab(f["machine"], space, f["path"], argv)
                    f["last_space"] = space
                    msg = f"opened {addr} in a new tab"
                else:
                    name = "~" if hc.is_home(f["path"]) else f["name"]
                    addr, f["last_space"] = await b.new_space(f["machine"], f["path"], argv, name)
                    msg = f"opened {addr} in a new space {name}"
                self.save_mem()
            except hc.BackendError as e:
                return self.notify(str(e), severity="error", timeout=8)
            if self.popup:
                return self.action_close()
            self.notify(msg)
            self.action_refresh()
        self.run_worker(go(), group="jump", exclusive=True)

    def move_session(self, key, sid, target, live, argv_for):
        """Move a session to another folder on the same machine; a live (idle) one is ended first and resumed there.

        The move runs `autorun move-session` on the folder's host (ssh for a
        remote one), so the transcript files are handled where they are.
        """
        f = self.mem["folders"][key]
        h = host_of(f["machine"])
        if h not in self.hosts:
            return self.notify(f"autorun is not set up on {h} (hosts.toml); cannot move sessions there",
                               severity="warning")

        async def go():
            if live:
                try:
                    await self.backend.kill(live["target"])
                except hc.BackendError as e:
                    return self.notify(str(e), severity="error", timeout=8)
                await asyncio.sleep(1.0)  # let claude finish its last transcript write
            ok, out = await self.call(h, "move-session", sid, target, "--from", f["path"], timeout=60)
            if not ok:
                return self.notify(f"move: {out.strip()[-200:]}", severity="error", timeout=10)
            res = json.loads(out)
            dest = self.entry(f["machine"], res["new_root"])
            self.save_mem()
            self.past.pop(key, None)
            self.past.pop(dest["key"], None)
            self.notify(f"moved {sid[:8]} to {dest['name']} ({res['rewritten']} cwd fields rewritten)")
            if isinstance(self.screen, ProjectScreen):
                self.screen.load()
            if live:
                await self.fetch_live()
                self.jump(dest["key"], None, argv_for(res.get("profile_account")))
        self.run_worker(go(), group="move")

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
            return self.notify(f"autorun is not set up on {h} (hosts.toml)", severity="warning")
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
        if p["enabled"]:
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
        if not p:
            return self.unmarked()
        p["state"] = "starting"
        self.changed()
        self.send(h, "run-now", p["name"])
        self.notify(f"autorun: starting {p['name']} on {h}")
        self.set_timer(3, self.action_refresh)

    def action_unblock(self):
        h, p = self.current()
        if p and p["blocked"]:
            p["blocked"], p["state"] = None, "ready"
            self.changed()
            self.send(h, "unblock", p["name"])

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
        from autorun.ui import ProjectForm
        accs = [(self.acc_label(a["email"]), a["email"]) for a in self.accounts()]

        def done(ok):
            if ok:
                self.notify("project saved")
                self.action_refresh()
        self.push_screen(ProjectForm(self.online() or self.hosts, accs, h, p), done)

    # ------------------------------------------------------------ global actions
    def set_cap(self, email, weekday, value):
        """Optimistically set one daily cap of an account (by email) on all hosts (debounced)."""
        for h in self.online():
            st = self.data[h]["status"]
            st["config"].setdefault("caps", {}).setdefault(email, {})[weekday] = value
            for a in st["accounts"]:
                if a["email"] == email and a.get("weekday") == weekday:
                    a["cap"] = value
            self.debounce(("cap", h, email, weekday), 0.6,
                          lambda h=h: self.send(h, "set", "cap", email, weekday, str(value)))

    def action_budget(self):
        if self.main_status():
            from autorun.admin import BudgetScreen
            self.push_screen(BudgetScreen())

    def action_accounts(self):
        from autorun.admin import AccountsScreen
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

    def action_settings(self):
        st = self.main_status()
        if not st:
            return
        from autorun.ui import SettingsScreen

        def apply(changes):
            for k, v in (changes or {}).items():
                for h in self.online():
                    self.data[h]["status"]["config"][k] = v
                    self.send(h, "set", k, json.dumps(v))
            if changes:
                self.notify(f"saved {', '.join(changes)} on {len(self.online())} machine(s)")
                self.changed()
        self.push_screen(SettingsScreen(st["config"]), apply)


PROCS = hc.PROCS  # autorun/ssh subprocesses share the backend's kill list


def run(popup=False):
    """Start the hub; `popup` for an hc-tui popup key (Esc/q close, Enter closes after acting)."""
    import os
    AutorunApp(popup).run()
    hc.kill_all()
    sys.stdout.flush()
    os._exit(0)  # the terminal is restored; skip waiting for worker threads and interpreter teardown
