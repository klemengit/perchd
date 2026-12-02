"""Shared TUI pieces: colours, small renderers, the breadcrumb and the dialogs."""

import time
from datetime import datetime

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Label, Select, Static

from autorun import core
from autorun.theme import P

# Rich-text colours, all from the Tokyo Night palette in theme.py.
FG, FG_DARK, DIM, DARK3, INK = P["fg"], P["fg_dark"], P["comment"], P["dark3"], P["bg"]
BLUE, CYAN, MAGENTA, GREEN, TEAL = P["blue"], P["cyan"], P["magenta"], P["green"], P["teal"]
AMBER, ORANGE, RED, TRACK = P["yellow"], P["orange"], P["red"], P["bg_highlight"]
SELECTION = P["selection"]
STATE_COLOR = {"running": BLUE, "ready": TEAL, "paused": AMBER, "blocked": RED, "done": GREEN,
               "offline": DIM, "starting": CYAN, "off": DIM, "archived": DIM}
STATE_GLYPH = {"running": "●", "ready": "○", "paused": "‖", "blocked": "✕", "done": "✓", "starting": "●",
               "offline": "·", "off": "·", "archived": "·"}
LIVE_COLOR = {"waiting": ORANGE, "working": BLUE, "idle": DIM}
LIVE_GLYPH = {"waiting": "●", "working": "●", "idle": "○"}


def state_text(st):
    """'✓ done' etc. in the state's colour."""
    return Text(f"{STATE_GLYPH.get(st, '·')} {st}", STATE_COLOR.get(st, FG))


def level(frac):
    """Blue below 70 %, yellow below 90 %, red above."""
    return BLUE if frac < 0.7 else AMBER if frac < 0.9 else RED


def bar(value, maxv, width, marker=None, color=None):
    """A thin bar: track in bg_highlight, fill coloured by level (or `color`), pace marker in fg_dark."""
    frac = 0.0 if value is None else min(max(value / maxv, 0.0), 1.0)
    n, col = round(frac * width), color or level(frac)
    m = None if marker is None else min(width - 1, int(marker / maxv * width))
    t = Text()
    for i in range(width):
        t.append("┃" if i == m else "━", FG_DARK if i == m else col if i < n else TRACK)
    return t


class Table(DataTable):
    """DataTable with a thin blue bar (▎) left of the selected row, in the row-label gutter."""

    def __init__(self, **kw):
        kw.setdefault("cursor_type", "row")
        kw.setdefault("zebra_stripes", False)
        kw.setdefault("cursor_foreground_priority", "renderable")
        super().__init__(**kw)
        self.show_row_labels = True
        self._marked = None

    def add_row(self, *cells, **kw):
        kw.setdefault("label", Text(" "))
        return super().add_row(*cells, **kw)

    def clear(self, columns=False):
        self._marked = None
        return super().clear(columns)

    def on_data_table_row_highlighted(self, ev):
        self.mark()

    def mark(self):
        """Move the ▎ to the cursor row."""
        try:
            key = self.coordinate_to_cell_key((self.cursor_row, 0)).row_key if self.row_count else None
        except Exception:
            key = None
        if key == self._marked:
            return
        for k, label in ((self._marked, " "), (key, "▎")):
            if k is not None and k in self.rows:
                self.rows[k].label = Text(label, BLUE)
        self._marked = key
        self._clear_caches()
        self.refresh()


def ago(iso):
    """Compact duration between now and an ISO time: '3d 6h', '2h 14m', '5m'."""
    if not iso:
        return "-"
    s = abs(datetime.fromisoformat(iso).timestamp() - time.time())
    d, h, m = int(s // 86400), int(s % 86400 // 3600), int(s % 3600 // 60)
    return f"{d}d {h}h" if d else f"{h}h {m}m" if h else f"{m}m"


def tokens(n):
    """1234567 -> '1.2M', 45300 -> '45k'."""
    if not n:
        return "-"
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e3 else str(n)


def live_text(agents):
    """'● 1 waiting  ● 2 working' for a list of live agents (orange, blue; ○ idle in comment)."""
    t = Text()
    for state in ("waiting", "working", "idle"):
        n = sum(a["state"] == state for a in agents)
        if n:
            if t:
                t.append("  ")
            t.append(f"{LIVE_GLYPH[state]} ", LIVE_COLOR[state]).append(f"{n} {state}", FG if state != "idle" else DIM)
    return t if t else Text("-", DIM)


def crumb(*parts, right=""):
    """Breadcrumb line: ' autorun › projects › name', with a dim note on the right."""
    t = Text().append(" autorun", f"bold {MAGENTA}")
    for i, p in enumerate(parts):
        t.append(" › ", DARK3).append(p, f"bold {FG}" if i == len(parts) - 1 else FG)
    if right:
        t.append("   " + right, DIM)
    return t


class KeyBar(Static):
    """Key hints that wrap onto as many lines as the width needs.

    Reads the screen's `KEYS`: a list of (key, label) in display order
    (navigation first, then actions, rare ones last). An item never splits
    across lines.
    """

    DEFAULT_CSS = "KeyBar { dock: bottom; height: auto; background: $tn-bg-dark; padding: 0 1; }"

    def render(self):
        items = list(getattr(self.screen, "KEYS", []))
        if getattr(self.app, "popup", False):  # popup mode: Esc closes the hub, Backspace goes back
            items = [(k.replace("esc", "⌫"), lbl) if lbl == "back" else (k, lbl) for k, lbl in items]
            if not any(lbl == "close" for _, lbl in items):
                items.append(("esc q", "close"))
        width = max(20, self.content_size.width or self.app.size.width - 2)
        t, used = Text(), 0
        for key, label in items:
            n = len(key) + 1 + len(label)
            if used and used + 3 + n > width:
                t.append("\n")
                used = 0
            elif used:
                t.append(" · ", DARK3)
                used += 3
            t.append(key, BLUE).append(" " + label, DIM)
            used += n
        return t


# ---------------------------------------------------------------- dialogs
class LogScreen(ModalScreen):
    """Modal with a long text (last run output)."""

    BINDINGS = [Binding("escape,q", "dismiss", "close")]

    def __init__(self, title, text):
        super().__init__()
        self.title_, self.text = title, text

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="logbox") as v:
            v.border_title = self.title_
            v.border_subtitle = "esc to close"
            yield Static(Text(self.text))


class ConfirmScreen(ModalScreen):
    """Yes/no question; dismisses with True or False."""

    BINDINGS = [Binding("escape,n", "dismiss(False)", "no"), Binding("y", "dismiss(True)", "yes")]

    def __init__(self, title, text, yes="Yes"):
        super().__init__()
        self.title_, self.text, self.yes = title, text, yes

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as v:
            v.border_title = self.title_
            yield Static(self.text, classes="msg")
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="no")
                yield Button(self.yes, variant="error", id="yes")

    def on_button_pressed(self, ev: Button.Pressed):
        self.dismiss(ev.button.id == "yes")


class InputScreen(ModalScreen):
    """Single text field; dismisses with the value or None."""

    BINDINGS = [Binding("escape", "dismiss(None)", "cancel")]

    def __init__(self, title, label, value=""):
        super().__init__()
        self.title_, self.label, self.value = title, label, value

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as v:
            v.border_title = self.title_
            yield Label(self.label)
            yield Input(self.value, id="val")

    def on_input_submitted(self, ev: Input.Submitted):
        self.dismiss(ev.value.strip())


class PickHostScreen(ModalScreen):
    """Choose a target host."""

    BINDINGS = [Binding("escape", "dismiss(None)", "cancel")]

    def __init__(self, hosts):
        super().__init__()
        self.hosts = hosts

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog") as v:
            v.border_title = "Copy accounts to host"
            yield Select([(h, h) for h in self.hosts], value=self.hosts[0], allow_blank=False, id="t")
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="no")
                yield Button("Next", variant="primary", id="yes")

    def on_button_pressed(self, ev: Button.Pressed):
        self.dismiss(self.query_one(Select).value if ev.button.id == "yes" else None)


class SettingsScreen(ModalScreen):
    """Global settings; saved to every host because the cap is account-wide."""

    FIELDS = [("start_time", "Window start"), ("end_time", "Window end"),
              ("daily_cap_pct", "Default daily cap %"), ("max_5h_pct", "Max 5-hour %"),
              ("max_7d_pct", "Max 7-day %"), ("max_minutes", "Max minutes per run")]
    BINDINGS = [Binding("escape", "dismiss(None)", "cancel")]

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg

    def compose(self) -> ComposeResult:
        with Grid(classes="form") as g:
            g.border_title = "Settings (all hosts)"
            g.border_subtitle = "tab next field · esc cancel"
            for key, label in self.FIELDS:
                yield Label(label)
                yield Input(str(self.cfg.get(key, core.DEFAULTS[key])), id=key)
            with Horizontal(classes="buttons span"):
                yield Button("Cancel", id="cancel")
                yield Button("Save", variant="primary", id="save")

    def on_button_pressed(self, ev: Button.Pressed):
        if ev.button.id == "cancel":
            return self.dismiss(None)
        out = {}
        for key, _ in self.FIELDS:
            v = self.query_one(f"#{key}", Input).value.strip()
            val = v if key.endswith("time") else core.parse_value(v)
            if val != self.cfg.get(key):
                out[key] = val
        self.dismiss(out)


class ProjectForm(ModalScreen):
    """Add or edit a project; `autorun add` runs on the chosen host and validates the path there."""

    BINDINGS = [Binding("escape", "dismiss(False)", "cancel")]

    def __init__(self, hosts, accounts, host=None, proj=None):
        super().__init__()
        self.hosts, self.accounts, self.host, self.proj = hosts, accounts, host, proj

    def compose(self) -> ComposeResult:
        p = self.proj or {}
        accs = [("auto", "auto")] + list(self.accounts)  # (label, email)
        acc = str(p.get("account", "auto"))
        with Grid(classes="form") as g:
            g.border_title = f"Edit {p['name']}" if p else "Add project"
            g.border_subtitle = "tab next field · esc cancel"
            yield Label("Machine")
            yield Select([(h, h) for h in self.hosts], value=self.host or self.hosts[0], allow_blank=False, id="host")
            for key, label, val in (("name", "Name", p.get("name", "")), ("path", "Path on machine", p.get("path", "")),
                                    ("roadmap", "Roadmap file", p.get("roadmap", "ROADMAP.md")),
                                    ("priority", "Priority 0-100", str(p.get("priority", 50)))):
                yield Label(label)
                yield Input(val, id=key)
            yield Label("Account")
            yield Select(accs, value=acc if acc in [v for _, v in accs] else "auto", allow_blank=False, id="account")
            yield Label("Autorun")
            yield Select([("on: scheduled runs", "on"), ("off: manual only", "off")],
                         value="on" if p.get("enabled", not p) else "off", allow_blank=False, id="autorun")
            yield Static(id="error", classes="error")
            with Horizontal(classes="buttons span"):
                yield Button("Cancel", id="cancel")
                yield Button("Save", variant="primary", id="save")

    async def on_button_pressed(self, ev: Button.Pressed):
        if ev.button.id == "cancel":
            return self.dismiss(False)
        v = {k: self.query_one(f"#{k}", Input).value.strip() for k in ("name", "path", "roadmap", "priority")}
        host = self.query_one("#host", Select).value
        err = self.query_one("#error", Static)
        if not v["name"] or not v["path"] or not v["priority"].isdigit():
            return err.update("name, path and a numeric priority are required")
        err.update(Text("checking on the machine...", DIM))
        ok, out = await self.app.call(host, "add", v["name"], v["path"], "--roadmap", v["roadmap"] or "ROADMAP.md",
                                      "--priority", v["priority"], "--account", str(self.query_one("#account", Select).value),
                                      "--autorun", self.query_one("#autorun", Select).value)
        if not ok:
            return err.update(out.strip().splitlines()[-1] if out.strip() else "failed")
        if self.proj and (host, v["name"]) != (self.host, self.proj["name"]):
            await self.app.call(self.host, "remove", self.proj["name"])  # renamed or moved
        self.dismiss(True)
