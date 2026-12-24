"""Budget and cswap-accounts screens (shared allowances and accounts across hosts)."""

import subprocess
import sys
from datetime import datetime

from perchd import core
from perchd.folders import runs_of

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import DataTable, Static

from perchd.ui import (AMBER, CYAN, DIM, FG, MAGENTA, RED, TEAL, CURSOR_BG, WHITE, InlinePrompt, InputScreen, Table,
                        KeyBar, HopBar, PickHostScreen, bar, crumb, cursor_mark, rule)


class BudgetPanel(Widget, can_focus=True):
    """Seven daily allowances of one account, Day 1..7 from its weekly reset; unused ones carry forward."""

    BINDINGS = [Binding("up,k", "move(-1)", "up", show=False), Binding("down,j", "move(1)", "down", show=False),
                Binding("minus", "adjust(-1)", "-1%", key_display="-"),
                Binding("plus,equals_sign", "adjust(1)", "+1%", key_display="+")]

    def __init__(self, b):
        super().__init__()
        self.b = b
        self.row = next((i for i, d in enumerate(b["days"]) if d["today"]), 0)

    def action_move(self, d):
        self.row = (self.row + d) % 7
        self.refresh()

    def action_adjust(self, d):
        day = self.b["days"][self.row]  # Day N of this account's week, for this and the next weeks
        new = max(0.0, day["cap"] + d)
        day["cap"] = new
        cum = 0.0
        for x in self.b["days"]:
            cum += x["cap"]
            x["allowed"] = round(cum, 2)
            if x["today"]:
                self.b["allowed"] = x["allowed"]
        self.b["cap_sum"] = sum(x["cap"] for x in self.b["days"])
        self.app.set_cap(self.b["email"], day["day"], new)
        self.refresh()

    def on_focus(self):
        self.refresh()

    def on_blur(self):
        self.refresh()

    def render(self):
        b, width = self.b, max(20, self.content_size.width - 1)
        side = f"used {b['week_used']}%"
        if b.get("allowed") is not None:
            side += f" of {b['allowed']:g}% so far"
        if b.get("reset"):
            r = datetime.fromisoformat(b["reset"]).astimezone(core.zone())
            side += f" · resets {r:%a %H:%M}"
        t = rule(self.app.acc_label(b["email"]), width, side)
        for i, d in enumerate(b["days"]):
            sel = i == self.row and self.has_focus
            line = Text(f"   {d['weekday']}  ", f"bold {WHITE}" if d["today"] else FG)
            n = min(16, max(1 if d["cap"] else 0, round(d["cap"] / 100 * 16)))
            line.append(("━" * n).ljust(16), MAGENTA).append(f" {d['cap']:>3g}%", FG)
            if d["spent"] is None:
                line.append("    no data" if d.get("past") else "    plan", DIM)
            else:
                line.append(f"    spent {d['spent']:.1f}%", FG if d["today"] else DIM)
                if d["spent"] > d["cap"]:
                    line.append("  autorun held", DIM)
            if sel:
                line.pad_right(max(0, width - 1 - line.cell_len))
                line.stylize(f"on {CURSOR_BG}")
            t.append("\n").append_text(cursor_mark(sel)).append_text(line)
        if abs(b["cap_sum"] - 100) > 0.01:
            t.append(f"\n     allowances sum {b['cap_sum']:g}% / 100%", DIM)
            if b["cap_sum"] > 100:
                t.append("  (max 7-day % still applies)", DIM)
        return t


class BudgetScreen(Screen):
    """Allowances per account and day of its week; changes go to all hosts."""

    BINDINGS = [Binding("h,left", "app.pop_screen", "back")]
    HELP = [("move", [("j k", "day"), ("tab", "next account"), ("h ⌫", "back")]),
            ("this row", [("- +", "allowance -1/+1 %")]), ("more", [("q", "close the hub")])]

    @property
    def FOOT(self):
        return [("- +", "allowance"), ("tab", "next account"), ("?", "keys"), ("h", "back"),
                ("q", "hide" if self.app.resident else "close")]

    def compose(self) -> ComposeResult:
        yield Static(Text("  ").append("budget", f"bold {WHITE}")
                     .append("  autorun only: it waits once the day's allowance is used; "
                             "your own sessions are not limited", DIM), id="budgethead")
        with VerticalScroll(id="budgets", can_focus=False):
            seen = set()  # each account once, by email, from the first host that has it
            for h in self.app.online():
                for b in self.app.data[h]["status"].get("budget", []):
                    if b["email"] not in seen:
                        seen.add(b["email"])
                        yield BudgetPanel(b)
        yield HopBar()

    def on_mount(self):
        panels = self.query(BudgetPanel)
        if panels:
            panels.first().focus()


class AccountsScreen(Screen):
    """cswap accounts on every host."""

    BINDINGS = [Binding("h,left", "app.pop_screen", "back"), Binding("j", "cursor(1)", show=False),
                Binding("k", "cursor(-1)", show=False), Binding("n", "alias", "alias"),
                Binding("x", "toggle", "enable/disable"), Binding("plus,N", "add_account", "add account"),
                Binding("C", "copy", "copy to host"), Binding("R", "reload", "refresh")]
    KEYS = [("h ⌫", "back"), ("j k", "move"), ("n", "alias"), ("x", "enable/disable"), ("+", "add account"),
            ("C", "copy to host"), ("R", "refresh")]
    HELP = [("move", [("j k", "move"), ("h ⌫", "back")]),
            ("this row", [("n", "alias"), ("x", "enable/disable")]),
            ("more", [("+", "add account"), ("C", "copy to host"), ("R", "refresh"), ("q", "close the hub")])]

    def compose(self) -> ComposeResult:
        yield Static(crumb("projects", "accounts", right="per machine; autorun skips disabled accounts"),
                     classes="top")
        t = Table(id="acctable")
        t.border_title = "accounts"
        yield t
        yield KeyBar()

    def on_mount(self):
        t = self.query_one(DataTable)
        for c, w in (("host", 8), ("#", 2), ("email", 30), ("alias", 8), ("state", 10),
                     ("usage", 6), ("5h", 11), ("7d", 11)):
            t.add_column(c, width=w)
        self.fill()
        t.focus()

    def action_cursor(self, d):
        t = self.query_one(DataTable)
        t.action_cursor_down() if d > 0 else t.action_cursor_up()

    def fill(self):
        t = self.query_one(DataTable)
        keep, self.rows = t.cursor_row, []
        t.clear()
        for h in self.app.hosts:
            d = self.app.data[h]
            if not d["status"] or d["ok"] is False:
                t.add_row(Text(h, DIM), "", Text("offline", DIM), "", "", "", "", "")
                self.rows.append((h, None))
                continue
            for a in d["status"]["accounts"]:
                dis = a.get("disabled")
                t.add_row(Text(h, CYAN), Text(a["number"], DIM), Text(a["email"], FG), Text(a.get("alias") or "-", MAGENTA),
                          Text("○ disabled", AMBER) if dis else Text("● enabled", TEAL),
                          Text(a.get("usage_status", "?"), DIM if a.get("usage_status") == "ok" else RED),
                          bar(a["h5"], 100, 5).append(f" {a['h5'] if a['h5'] is not None else '-':>4}%"),
                          bar(a["d7"], 100, 5).append(f" {a['d7'] if a['d7'] is not None else '-':>4}%"))
                self.rows.append((h, a))
        t.commit()
        if self.rows:
            t.move_cursor(row=min(keep, len(self.rows) - 1))

    def sel(self):
        r = self.query_one(DataTable).cursor_row
        return self.rows[r] if 0 <= r < len(self.rows) else (None, None)

    async def run_cswap(self, host, *args, stdin=None):
        ok, out = await self.app.call(host, "cswap", *args, stdin=stdin, timeout=60)
        if not ok:
            self.app.notify(f"{host}: {out.strip()[-200:] or 'failed'}", severity="error")
        await self.app.fetch(host)
        self.fill()
        return ok, out

    def action_reload(self):
        async def go():
            await self.app._refresh()
            self.fill()
        self.run_worker(go())

    def action_alias(self):
        h, a = self.sel()
        if not a:
            return
        def done(v):
            if v is not None:
                args = ("alias", a["number"], v) if v else ("alias", a["number"], "--unset")
                self.run_worker(self.run_cswap(h, *args))
        self.app.push_screen(InputScreen(f"Alias for #{a['number']} on {h}", "Alias (empty removes it)",
                                         a.get("alias") or ""), done)

    def action_toggle(self):
        h, a = self.sel()
        if a:
            self.run_worker(self.run_cswap(h, "enable" if a.get("disabled") else "disable", a["number"]))

    def action_add_account(self):
        h, _ = self.sel()
        if not h:
            return
        cmd = ([sys.executable, "-m", "perchd", "add-account"] if h == "local"
               else ["ssh", "-t", *self.app.SSH_OPTS[:-4], h, f"{self.app.remote_cmd} add-account"])
        with self.app.suspend():
            print(f"\nAdding a cswap account on {h}: log in with the NEW account.\n")
            subprocess.run(cmd)
            input("\nPress Enter to return to perchd...")
        self.action_reload()

    def action_copy(self):
        h, _ = self.sel()
        targets = [x for x in self.app.online() if x != h]
        if not h or not targets:
            return self.app.notify("need a second online host", severity="warning")

        def chosen(target):
            if not target:
                return
            self.app.ask(f"copy the login credentials of ALL accounts from {h} to {target}? "
                         f"(accounts already there are kept)", lambda: self.run_worker(self.copy(h, target)))
        self.app.push_screen(PickHostScreen(targets), chosen)

    async def copy(self, src, dst):
        # Piped `cswap export -` -> `cswap import -`: the credentials only pass through memory.
        ok, data = await self.app.call(src, "cswap", "export", "-", timeout=60)
        if not ok:
            return self.app.notify(f"export failed: {data.strip()[-200:]}", severity="error")
        ok, _ = await self.run_cswap(dst, "import", "-", stdin=data.encode())
        if ok:
            self.app.notify(f"accounts copied {src} -> {dst}")


class SettingsScreen(Screen):
    """Global settings, one row each; Enter edits a value and saves it on every online machine.
    The number of parallel runs has one row per machine and is saved on that machine only."""

    FIELDS = [("start_time", "window start", "autorun starts (HH:MM)"), ("end_time", "window end", "autorun stops (HH:MM)"),
              ("max_5h_pct", "max 5-hour %", "no new run above this 5-hour usage"),
              ("max_7d_pct", "max 7-day %", "no new run above this weekly usage"),
              ("max_minutes", "max minutes per run", "0 = no limit")]
    BINDINGS = [Binding("enter", "edit", priority=True), Binding("e,l,right", "edit", show=False),
                Binding("escape,h,left", "app.pop_screen", show=False), Binding("j", "cursor(1)", show=False),
                Binding("k", "cursor(-1)", show=False), Binding("minus", "step(-1)", show=False),
                Binding("plus,equals_sign", "step(1)", show=False)]
    KEYS = [("esc h", "back"), ("j k", "move"), ("e", "edit and save"), ("- +", "parallel runs")]
    HELP = [("move", [("j k", "move"), ("esc h", "back")]),
            ("this row", [("⏎ e l", "edit, save on all machines"),
                          ("- +", "parallel runs of one machine -1/+1")]), ("more", [("q", "close the hub")])]

    def compose(self) -> ComposeResult:
        yield Static(crumb("projects", "settings", right="all machines"), classes="top")
        t = Table(id="settable")
        t.border_title = "settings"
        yield t
        yield KeyBar()

    def on_mount(self):
        t = self.query_one(DataTable)
        for c, w in (("setting", 22), ("value", 10), ("", 60)):
            t.add_column(c, width=w)
        self.refresh_view()
        t.focus()

    def check_action(self, action, parameters):
        """Enter in the prompt submits it; it does not start another edit."""
        return not (action == "edit" and isinstance(getattr(self.app.focused, "parent", None), InlinePrompt))

    def cfg(self):
        return (self.app.main_status() or {}).get("config", {})

    def refresh_view(self):
        t, cfg = self.query_one(DataTable), self.cfg()
        keep = t.cursor_row
        t.clear()
        for key, label, hint in self.FIELDS:
            t.add_row(Text(label, FG), Text(str(cfg.get(key, core.DEFAULTS[key])), CYAN), Text(hint, DIM))
        for h in self.app.online():
            st = self.app.data[h]["status"]
            n = st["config"].get("max_parallel_runs")
            going = len(runs_of(st))
            t.add_row(Text(f"parallel runs {h}", FG), Text("-" if n is None else str(n), CYAN),
                      Text(f"{going} running now · - + change, this machine only" if n is not None
                           else f"{going} running now · its perchd is older: run perchd deploy {h}", DIM))
        curve = cfg.get("allowance_curve", core.DEFAULTS["allowance_curve"])
        t.add_row(Text("allowance curve", FG), Text(" ".join(f"{x:g}" for x in curve), CYAN),
                  Text("% per day of each account's week; edit on the budget screen (b)", DIM))
        t.commit()
        t.move_cursor(row=keep)

    def action_cursor(self, d):
        t = self.query_one(DataTable)
        t.action_cursor_down() if d > 0 else t.action_cursor_up()

    def row_host(self):
        """The machine of the parallel-runs row under the cursor, or None."""
        i = self.query_one(DataTable).cursor_row - len(self.FIELDS)
        hosts = self.app.online()
        return hosts[i] if 0 <= i < len(hosts) else None

    def set_parallel(self, host, n):
        old = self.app.data[host]["status"]["config"].get("max_parallel_runs")
        if old is None:
            return self.app.notify(f"perchd on {host} is too old for this; run perchd deploy {host}", severity="error")
        if not 1 <= n <= core.MAX_PARALLEL:
            return self.app.notify(f"parallel runs: 1 to {core.MAX_PARALLEL}", severity="warning")
        if n != old:
            self.app.set_host_setting(host, "max_parallel_runs", n)

    def action_step(self, d):
        if h := self.row_host():
            old = self.app.data[h]["status"]["config"].get("max_parallel_runs")
            self.set_parallel(h, (old or 0) + d)

    def action_edit(self):
        row = self.query_one(DataTable).cursor_row
        if h := self.row_host():
            def typed(text):
                if not text.strip().isdigit():
                    return self.app.notify(f"parallel runs: 1 to {core.MAX_PARALLEL}", severity="error")
                self.set_parallel(h, int(text))
            old = self.app.data[h]["status"]["config"].get("max_parallel_runs", "")
            return self.app.prompt(f"parallel runs {h}: ", str(old), typed)
        if row >= len(self.FIELDS):
            return self.app.notify("the allowance curve is edited on the budget screen (b)")
        key, label, _ = self.FIELDS[row]
        old = self.cfg().get(key, core.DEFAULTS[key])

        def done(text):
            val = parse_setting(key, text)
            if val is None:
                return self.app.notify(f"{label}: " + ("use HH:MM, 00:00 to 23:59" if key.endswith("time")
                                                       else "use a number, 0 or more"), severity="error")
            if val != old:
                self.app.set_setting(key, val)
        self.app.prompt(f"{label}: ", str(old), done)


class ProjectEditScreen(Screen):
    """Edit one autorun project, one row each; every change is saved at once with `perchd add` on its machine."""

    TEXT = ("name", "path", "roadmap", "priority")
    ROWS = [("machine", "machine", "Enter: pick a machine (moves the project)"),
            ("name", "name", "renaming removes the old entry"),
            ("path", "path on machine", "checked on the machine"),
            ("roadmap", "roadmap file", "optional; the agent finds the plan anyway"),
            ("priority", "priority", "0-100, higher runs first"),
            ("account", "account", "Enter: pick an account; auto = any"),
            ("enabled", "autorun", "Enter: on (scheduled) or off (manual only)")]
    BINDINGS = [Binding("enter", "edit", priority=True), Binding("e,l,right,space", "edit", show=False),
                Binding("escape,h,left,backspace", "app.pop_screen", show=False), Binding("j", "cursor(1)", show=False),
                Binding("k", "cursor(-1)", show=False)]
    KEYS = [("esc h", "back"), ("j k", "move"), ("e", "edit or next option")]
    HELP = [("move", [("j k", "move"), ("esc h ⌫", "back")]),
            ("this row", [("⏎ e l space", "edit or next option")]), ("more", [("q", "close the hub")])]

    def __init__(self, hosts, accounts, host, proj):
        super().__init__()
        self.hosts, self.accounts, self.host = list(hosts), list(accounts), host
        self.p = {"name": proj["name"], "path": proj.get("path", ""), "roadmap": proj.get("roadmap") or "ROADMAP.md",
                  "priority": int(proj.get("priority", 50)), "account": str(proj.get("account") or "auto"),
                  "enabled": bool(proj.get("enabled", True))}
        self.busy = False

    def compose(self) -> ComposeResult:
        yield Static(self.crumb(), classes="top", id="projtop")
        t = Table(id="projtable")
        t.border_title = f"edit {self.p['name']}"
        yield t
        yield KeyBar()

    def crumb(self, note=""):
        return crumb("projects", f"edit {self.p['name']}", right=note or self.host)

    def on_mount(self):
        t = self.query_one(DataTable)
        for c, w in (("field", 22), ("value", 40), ("", 50)):
            t.add_column(c, width=w)
        self.refresh_view()
        t.focus()

    def check_action(self, action, parameters):
        """Enter in the prompt submits it; it does not start another edit."""
        return not (action == "edit" and isinstance(getattr(self.app.focused, "parent", None), InlinePrompt))

    def shown(self, key):
        v = self.host if key == "machine" else self.p[key]
        if key == "account":
            return self.app.acc_label(v)
        return ("on" if v else "off") if key == "enabled" else str(v)

    def refresh_view(self):
        t = self.query_one(DataTable)
        keep = t.cursor_row
        t.clear()
        for key, label, hint in self.ROWS:
            t.add_row(Text(label, FG), Text(self.shown(key), CYAN), Text(hint, DIM))
        t.commit()
        t.move_cursor(row=keep)
        self.query_one("#projtop", Static).update(self.crumb())

    def action_cursor(self, d):
        t = self.query_one(DataTable)
        t.action_cursor_down() if d > 0 else t.action_cursor_up()

    def action_edit(self):
        if self.busy:
            return
        key, label, _ = self.ROWS[self.query_one(DataTable).cursor_row]
        if key in self.TEXT:
            def done(text):
                text = text.strip()
                if key == "priority":
                    if not (text.isdigit() and 0 <= int(text) <= 100):
                        return self.app.notify("priority: use a whole number, 0 to 100", severity="error")
                    text = int(text)
                elif key != "roadmap" and not text:
                    return self.app.notify(f"{label}: cannot be empty", severity="error")
                elif key == "roadmap" and not text:
                    text = "ROADMAP.md"
                if text != self.p[key]:
                    self.change(key, text)
            return self.app.prompt(f"{label}: ", str(self.p[key]), done)
        if key == "machine":
            opts, cur = self.hosts, self.host
        elif key == "account":
            opts, cur = ["auto"] + [a for a in self.accounts if a != "auto"], self.p["account"]
        else:
            opts, cur = [True, False], self.p["enabled"]
        if len(opts) < 2:
            return self.app.notify(f"{label}: no other option", severity="warning")
        if key == "enabled" or len(opts) == 2:  # two options: Enter switches
            return self.change(key, opts[(opts.index(cur) + 1) % len(opts) if cur in opts else 0])

        def picked(v):  # more options: pick from a list, so a move happens once
            if v is not None and v != cur:
                self.change(key, v)
        self.app.push_screen(PickHostScreen(opts, label, cur), picked)

    def change(self, key, value):
        host = value if key == "machine" else self.host
        new = self.p if key == "machine" else dict(self.p, **{key: value})
        self.busy = True
        self.query_one("#projtop", Static).update(self.crumb("checking on the machine..."))
        self.run_worker(self.save(host, new))

    async def save(self, host, new):
        """Run `add` on `host` (it validates the path there), then drop the old entry if the name or host changed."""
        try:
            ok, out = await self.app.call(host, "add", new["name"], new["path"], "--roadmap", new["roadmap"],
                                          "--priority", str(new["priority"]), "--account", new["account"],
                                          "--autorun", "on" if new["enabled"] else "off")
            if not ok:
                return self.app.notify(out.strip().splitlines()[-1] if out.strip() else "failed", severity="error")
            if (host, new["name"]) != (self.host, self.p["name"]):
                await self.app.call(self.host, "remove", self.p["name"])  # renamed or moved
            self.host, self.p = host, dict(new)
            self.query_one(DataTable).border_title = f"edit {self.p['name']}"
            self.app.notify("saved")
            self.app.action_refresh()
        finally:
            self.busy = False
            self.refresh_view()


def parse_setting(key, text):
    """Value of a setting typed as text: 'HH:MM' for times, a number >= 0 otherwise; None if invalid."""
    text = text.strip()
    if key.endswith("time"):
        h, _, m = text.partition(":")
        return f"{int(h):02d}:{int(m):02d}" if h.isdigit() and m.isdigit() and int(h) < 24 and int(m) < 60 else None
    v = core.parse_value(text)
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None
