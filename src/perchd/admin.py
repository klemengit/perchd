"""Budget and cswap-accounts screens (shared caps and accounts across hosts)."""

import subprocess
import sys
from datetime import datetime

from perchd import core

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import DataTable, Static

from perchd.ui import (AMBER, CYAN, DIM, FG, GREEN, MAGENTA, RED, BLUE, TEAL, TRACK, SELECTION, InputScreen, Table,
                        KeyBar, PickHostScreen, ago, bar, crumb)


class BudgetPanel(Widget, can_focus=True):
    """Seven daily allowances of one account, ordered from its weekly reset; unused ones carry forward."""

    BINDINGS = [Binding("up,k", "move(-1)", "up", show=False), Binding("down,j", "move(1)", "down", show=False),
                Binding("minus", "adjust(-1)", "-1%", key_display="-"),
                Binding("plus,equals_sign", "adjust(1)", "+1%", key_display="+")]

    def __init__(self, b):
        super().__init__()
        self.b = b
        self.row = next((i for i, d in enumerate(b["days"]) if d["today"]), 0)

    def on_mount(self):
        self.border_title = self.app.acc_label(self.b["email"])

    def action_move(self, d):
        self.row = (self.row + d) % 7
        self.refresh()

    def action_adjust(self, d):
        day = self.b["days"][self.row]
        if day["past"] and not day["today"]:
            return self.app.notify("past day: its allowance is already counted", severity="warning")
        new = max(0.0, day["cap"] + d)
        for x in self.b["days"]:  # caps are per weekday, so the same weekday follows
            if x["weekday"] == day["weekday"]:
                x["cap"] = new
        cum = 0.0
        for x in self.b["days"]:
            cum += x["cap"]
            x["allowed"] = round(cum, 2)
            if x["today"]:
                self.b["allowed"] = x["allowed"]
        self.b["cap_sum"] = sum(x["cap"] for x in self.b["days"])
        self.app.set_cap(self.b["email"], day["weekday"], new)
        self.refresh()

    def render(self):
        b, w = self.b, max(6, self.content_size.width - 44)
        scale = max(20.0, max(d["cap"] for d in b["days"]))
        t = Text()
        for i, d in enumerate(b["days"]):
            sel = i == self.row and self.has_focus
            line = Text("▎", BLUE) if sel else Text("›" if i == self.row else " ", DIM)
            line.append(f"Day {d['day']}  {d['weekday']}  ", f"bold {FG}" if d["today"] else FG)
            line.append_text(bar(d["cap"], scale, w, color=MAGENTA)).append(f" {d['cap']:>4g}%  ", FG)
            if "allowed" in d:
                line.append(f"Σ {d['allowed']:>4g}%  ", DIM)
            if d["spent"] is None:
                line.append("no data" if d.get("past") else "plan", DIM)
            else:
                col = RED if d["spent"] > d["cap"] else AMBER if d["spent"] > 0.9 * d["cap"] else GREEN
                line.append(f"spent {d['spent']:.1f}%", col)
            if d["today"]:
                line.stylize(f"on {TRACK}")
            if sel:
                line.stylize(f"on {SELECTION}")
            t.append_text(line.append("\n"))
        over = b["cap_sum"] > 100
        t.append("\nallowances sum ", DIM).append(f"{b['cap_sum']:g}% / 100%", RED if over else GREEN)
        if over:
            t.append("  OVER: the week runs out first", f"bold {RED}")
        t.append("\nused ", DIM).append(f"{b['week_used']}%", FG)
        if b.get("allowed") is not None:
            t.append(" of ", DIM).append(f"{b['allowed']:g}%", FG).append(" allowed so far", DIM)
        if b.get("reset"):
            r = datetime.fromisoformat(b["reset"]).astimezone(core.zone())
            t.append(f"   resets {r:%a %H:%M} (in {ago(b['reset'])})", DIM)
        return t


class BudgetScreen(Screen):
    """Allowances per account and weekday; changes go to all hosts."""

    BINDINGS = [Binding("h,left", "app.pop_screen", "back")]
    KEYS = [("h ⌫", "back"), ("j k", "day"), ("- +", "allowance -1/+1 %"), ("tab", "next account")]

    def compose(self) -> ComposeResult:
        yield Static(crumb("projects", "budget", right="daily allowance in % of the weekly quota, unused carries forward; all hosts"),
                     classes="top")
        with Horizontal(id="budgets"):
            seen = set()  # each account once, by email, from the first host that has it
            for h in self.app.online():
                for b in self.app.data[h]["status"].get("budget", []):
                    if b["email"] not in seen:
                        seen.add(b["email"])
                        yield BudgetPanel(b)
        yield KeyBar()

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
