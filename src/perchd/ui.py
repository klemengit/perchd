"""Shared TUI pieces: colours, small renderers, the breadcrumb and the dialogs."""

import time
from datetime import datetime

from rich.text import Text
from textual.coordinate import Coordinate
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import DataTable, Input, Label, OptionList, Static

from perchd import core
from perchd.theme import P

# Rich-text colours, all from the Tokyo Night palette in theme.py.
FG, FG_DARK, DIM, DARK3, INK = P["fg"], P["fg_dark"], P["comment"], P["dark3"], P["bg"]
BLUE, CYAN, MAGENTA, GREEN, TEAL = P["blue"], P["cyan"], P["magenta"], P["green"], P["teal"]
AMBER, ORANGE, RED, TRACK = P["yellow"], P["orange"], P["red"], P["bg_highlight"]
SELECTION = P["selection"]
STATE_COLOR = {"running": BLUE, "ready": TEAL, "paused": AMBER, "blocked": RED, "done": GREEN,
               "offline": DIM, "starting": CYAN, "off": DIM, "archived": DIM, "needs sync": AMBER}
STATE_GLYPH = {"running": "●", "ready": "○", "paused": "‖", "blocked": "✕", "done": "✓", "starting": "●",
               "offline": "·", "off": "·", "archived": "·", "needs sync": "⇅"}
LIVE_COLOR = {"waiting": ORANGE, "working": BLUE, "idle": DIM}
LIVE_GLYPH = {"waiting": "●", "working": "●", "idle": "○"}


def state_text(st):
    """'✓ done' etc. in the state's colour."""
    return Text(f"{STATE_GLYPH.get(st, '·')} {st}", STATE_COLOR.get(st, FG))


def level(frac):
    """Blue below 70 %, yellow below 90 %, red above."""
    return BLUE if frac < 0.7 else AMBER if frac < 0.9 else RED


def limits_text(lim):
    """One line: who started a run and what stops it, values coloured by level ('by hand · allowance 34/50 · ...')."""
    t = Text()
    if "manual" in lim:
        t.append("by hand" if lim["manual"] else "scheduled", FG)
    parts = [("allowance", lim["d7"], lim["allowed"]), ("5h", lim["h5"], lim["max_5h"])]
    if lim["d7"] >= 0.7 * lim["max_7d"]:
        parts.append(("7d", lim["d7"], lim["max_7d"]))
    for name, v, mx in parts:
        t.append(" · " if t else "", DIM).append(f"{name} ", DIM).append(f"{v:.0f}/{mx:g}", level(v / mx if mx else 1))
    if lim.get("reset"):
        t.append(" · ", DIM).append(f"stops before reset {lim['reset']}", DIM)
    if lim.get("window_end"):
        t.append(" · ", DIM).append(f"window ends {lim['window_end']}", DIM)
    return t


def mark_match(text, query):
    """Make the first case-insensitive occurrence of `query` in the Text yellow bold; returns it."""
    i = text.plain.lower().find(query) if query else -1
    if i >= 0:
        text.stylize(f"bold {AMBER}", i, i + len(query))
    return text


class FilterLine(Horizontal):
    """The one-line filter above a list: '/ text   N of M match', hidden while empty and not focused."""

    DEFAULT_CSS = ("FilterLine { display: none; height: 1; } FilterLine Static { width: auto; } "
                   "#filter-count { padding-left: 3; }")

    def compose(self) -> ComposeResult:
        yield Static(Text("/ ", f"bold {AMBER}"))
        yield Input(id="filter")
        yield Static(id="filter-count")

    def open(self):
        self.display = True
        self.query_one(Input).focus()

    def typing(self):
        """The filter field has the focus (insert mode)."""
        return self.display and self.query_one(Input).has_focus

    def close(self):
        self.query_one(Input).value = ""
        self.display = False

    def count(self, shown, total):
        self.query_one("#filter-count", Static).update(Text(f"{shown} of {total} match", DIM))

    def on_descendant_blur(self):
        # not when the whole app loses focus: Textual then gives the field its focus back
        if self.app.app_focus and not self.query_one(Input).value:
            self.display = False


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
    """DataTable with perchd's defaults: row cursor, no zebra stripes, cell colours kept on the cursor row."""

    def __init__(self, **kw):
        kw.setdefault("cursor_type", "row")
        kw.setdefault("zebra_stripes", False)
        kw.setdefault("cursor_foreground_priority", "renderable")
        super().__init__(**kw)
        self._shown = []     # [(cells, kw)] as on screen
        self._staged = None  # rows collected between clear() and commit()

    # A refresh rebuilds the rows with clear() + add_row() + commit(). commit() compares them
    # with what is shown: no change costs nothing, changed cells are updated in place, and only
    # a different row list redraws the table (~100 ms with every cell rendered again).
    def clear(self, columns=False):
        if columns:
            super().clear(columns=True)
            self._shown = []
        self._staged = []
        return self

    def add_row(self, *cells, **kw):
        if self._staged is not None:
            self._staged.append((cells, kw))
            return None
        return super().add_row(*cells, **kw)

    def commit(self):
        new, self._staged = self._staged, None
        if new is None:
            return
        old = self._shown
        same = len(old) == len(new) and all(len(o[0]) == len(n[0]) and o[1] == n[1] for o, n in zip(old, new))
        if same:
            for r, (o, n) in enumerate(zip(old, new)):
                for c, (a, b) in enumerate(zip(o[0], n[0])):
                    if _sig(a) != _sig(b):
                        self.update_cell_at(Coordinate(r, c), b)
        else:
            super().clear()
            for cells, kw in new:
                super().add_row(*cells, **kw)
        self._shown = new


def _sig(x):
    """What a cell shows: text, base style and spans (rich's Text == ignores the base style)."""
    return (x.plain, str(x.style), tuple(x.spans)) if isinstance(x, Text) else x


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
    """Breadcrumb line: ' perchd › projects › name', with a dim note on the right."""
    t = Text().append(" perchd", f"bold {MAGENTA}")
    for i, p in enumerate(parts):
        t.append(" › ", DARK3).append(p, f"bold {FG}" if i == len(parts) - 1 else FG)
    if right:
        t.append("   " + right, DIM)
    return t


# Keys the bar leaves out: moving and opening are known; `?` lists them.
NAV_KEYS = {"j k", "h", "l", "⏎", "l ⏎", "h ⌫", "esc h", "←", "→", "↑ ↓", "PgUp PgDn"}
# Keys that work the same everywhere (views, filters, other screens, close): `?` lists them too.
COMMON_KEYS = {"q", "esc", "/", "i", "o", "a", "b", "c", "s", "S", "p", "R"}


# hop's style (see hopd's draw): no boxes, rule lines between groups, a yellow letter per row.
CURSOR_BG, RULE, WHITE = "#3a3a3a", P["border"], "#ffffff"
HOP_GLYPH = {"waiting": ("◐", AMBER), "working": ("●", GREEN), "idle": ("·", P["dark3"])}


def rule(name, width, right=""):
    """'   name ─────── right' across `width` columns."""
    t = Text(f"   {name} ", DIM, no_wrap=True, overflow="crop")
    right = f" {right}" if right else ""
    t.append("─" * max(2, width - t.cell_len - Text(right).cell_len - 1), RULE)
    return t.append(right, DIM)


def cursor_mark(selected):
    return Text("▌", f"bold {BLUE}") if selected else Text(" ")


def short_ago(iso):
    """One unit of the time since an ISO time, as in hop: 'now', '5m', '3h', '2d'."""
    if not iso:
        return "-"
    s = abs(datetime.fromisoformat(iso).timestamp() - time.time())
    return "now" if s < 60 else f"{int(s // 86400)}d" if s >= 86400 else f"{int(s // 3600)}h" if s >= 3600 else f"{int(s // 60)}m"


FILTER_KEYS = [("type", "filter"), ("↑↓", "move"), ("⏎", "open"), ("esc", "stop typing")]


class KeyBar(Static):
    """Key hints that wrap onto as many lines as the width needs.

    While the filter field has the focus it shows the keys of typing there.

    Reads the screen's `KEYS`: a list of (key, label) in display order. It
    shows only the actions of the cursor row and the screen: it drops the
    navigation keys (`NAV_KEYS`) and the common ones (`COMMON_KEYS`, 0-9) and
    ends with `? keys` (the help screen lists every key). An item never splits
    across lines.
    """

    DEFAULT_CSS = "KeyBar { dock: bottom; height: auto; background: $tn-bg-dark; padding: 0 1; }"

    _shown = None
    _lines = 0

    def sync(self):
        """Redraw only when the hints changed (cheap on every cursor move)."""
        t = self.render()
        if t.plain != self._shown:
            # Re-layout (~80 ms: the whole screen) only when the bar grows. It never shrinks
            # back, so moving between rows with more and fewer keys keeps the table still.
            lines = t.plain.count("\n") + 1
            grow = lines > self._lines
            self._shown, self._lines = t.plain, max(lines, self._lines)
            if grow:
                self.styles.min_height = self._lines
            self.refresh(layout=grow)

    def render(self):
        ask = getattr(self.app, "asking", None)
        if ask:  # an inline yes/no question replaces the key hints
            t = Text().append(ask[0], FG).append("  ")
            t.append("y", BLUE).append(" yes", DIM).append(" · ", DARK3).append("n", BLUE).append(" no", DIM)
            return t
        if getattr(self.screen.focused, "id", None) == "filter":
            items = FILTER_KEYS
        else:
            items = [kl for kl in getattr(self.screen, "KEYS", []) if kl[0] not in NAV_KEYS | COMMON_KEYS
                     and not kl[0].startswith("0-") and kl[1] != "close"]
            items.append(("?", "keys"))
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


class HopBar(KeyBar):
    """hop's help line: only the keys the screen lists in `FOOT`, without separators or a background."""

    DEFAULT_CSS = "HopBar { background: $tn-bg; padding: 0 2; }"

    def render(self):
        if getattr(self.app, "asking", None):
            return super().render()
        width = max(20, self.content_size.width or self.app.size.width - 4)
        t, used = Text(), 0
        for key, label in getattr(self.screen, "FOOT", []):
            n = len(key) + 1 + len(label)
            if used and used + 2 + n > width:  # an item never splits across lines
                t.append("\n")
                used = 0
            elif used:
                t.append("  ")
                used += 2
            t.append(key, FG).append(" " + label, DIM)
            used += n
        return t


# ---------------------------------------------------------------- dialogs
class LogScreen(ModalScreen):
    """Modal with a long text (last run output)."""

    BINDINGS = [Binding("escape", "dismiss", "close")]

    def __init__(self, title, text):
        super().__init__()
        self.title_, self.text = title, text

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="logbox") as v:
            v.border_title = self.title_
            v.border_subtitle = "esc to close"
            yield Static(Text(self.text))


class HelpScreen(ModalScreen):
    """Every key of the screen below, in groups; Esc, q or ? closes.

    `groups` is a list of (title, [(key, label), ...]); long lists split into two columns.
    """

    BINDINGS = [Binding("escape,q,question_mark", "dismiss", show=False, priority=True)]
    DEFAULT_CSS = """
    HelpScreen { align: center middle; }
    HelpScreen #helpbox { width: auto; max-width: 96%; height: auto; max-height: 90%; border: round $tn-border;
        background: $tn-bg; padding: 0 2; border-title-color: $tn-blue; border-subtitle-color: $tn-comment; }
    HelpScreen .col { width: auto; height: auto; margin: 0 2 0 0; background: $tn-bg; }
    """

    def __init__(self, groups, title="keys"):
        super().__init__()
        self.groups, self.title_ = [(g, ks) for g, ks in groups if ks], title

    def columns(self):
        """Split the groups into one or two columns of about equal height."""
        total = sum(len(ks) + 2 for _, ks in self.groups)
        if total <= 14 or len(self.groups) < 2:
            return [self.groups]
        left, n = [], 0
        for i, g in enumerate(self.groups):
            if n and n + (len(g[1]) + 2) / 2 > total / 2 or i == len(self.groups) - 1:
                break
            left.append(g)
            n += len(g[1]) + 2
        return [left, self.groups[len(left):]]

    def compose(self) -> ComposeResult:
        with Horizontal(id="helpbox") as b:
            b.border_title = self.title_
            b.border_subtitle = "esc to close"
            for cols in self.columns():
                w = max(len(k) for _, ks in cols for k, _ in ks)
                t = Text()
                for i, (g, ks) in enumerate(cols):
                    t.append(("\n" if i else "") + g + "\n", f"bold {AMBER}")
                    for k, lbl in ks:
                        t.append(k.ljust(w), BLUE).append("  " + lbl + "\n", DIM)
                t.rstrip()
                yield Static(t, classes="col")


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
    """Choose a target host from a short list: j k move, Enter picks, Esc cancels."""

    BINDINGS = [Binding("escape,h,left", "dismiss(None)", show=False), Binding("j", "down", show=False),
                Binding("k", "up", show=False), Binding("enter,l,right", "pick", show=False)]

    def __init__(self, hosts, title="Copy accounts to", current=None):
        super().__init__()
        self.hosts, self.title_, self.current = hosts, title, current

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog", id="hostpick") as v:
            v.border_title = self.title_
            yield OptionList(*[Text(h, FG) for h in self.hosts], id="hostlist")
            yield Static(Text("j k move · ⏎ pick · esc cancel", DIM))

    def on_mount(self):
        ol = self.query_one(OptionList)
        ol.focus()
        if self.current in self.hosts:
            ol.highlighted = self.hosts.index(self.current)

    def action_down(self):
        self.query_one(OptionList).action_cursor_down()

    def action_up(self):
        self.query_one(OptionList).action_cursor_up()

    def action_pick(self):
        i = self.query_one(OptionList).highlighted
        if i is not None:
            self.dismiss(self.hosts[i])

    def on_option_list_option_selected(self, ev):
        self.dismiss(self.hosts[ev.option_index])


# ---------------------------------------------------------------- conversation and inline prompt
def conv_text(items, clean=lambda s: s):
    """A session as a conversation: '❯ prompt' in blue, a dim tools line per turn, short replies."""
    t = Text()
    if not items:
        return Text("(no messages yet)", DIM)
    for x in items:
        if x["k"] == "user":
            if t:
                t.append("\n")
            t.append("❯ ", f"bold {BLUE}").append(x["t"].strip() + "\n", BLUE)
        elif x["k"] == "tools":
            t.append("· " + x["t"] + "\n", DIM)
        else:
            t.append(clean(x["t"]).rstrip() + "\n", FG_DARK)
            if x.get("cut"):
                t.append("…\n", DIM)
    return t


class PromptInput(Input):
    """The text field of an InlinePrompt: Enter submits, Esc cancels."""

    BINDINGS = [Binding("escape", "cancel", show=False)]

    def action_cancel(self):
        self.parent.finish(None)

    def on_input_submitted(self, ev: Input.Submitted):
        ev.stop()
        self.parent.finish(self.value.strip())


class InlinePrompt(Horizontal):
    """One-line question with a text field above the key bar (instead of a dialog)."""

    DEFAULT_CSS = """
    InlinePrompt { dock: bottom; height: 1; background: $tn-bg-highlight; padding: 0 1; }
    InlinePrompt Static { width: auto; color: $tn-fg; background: $tn-bg-highlight; }
    InlinePrompt Input { padding: 0 1; width: 1fr; background: $tn-bg-highlight; }
    InlinePrompt Input:focus { border: none; }
    """

    def __init__(self, label, value, on_done):
        super().__init__()
        self.label, self.value, self.on_done = label, value, on_done

    def compose(self) -> ComposeResult:
        yield Static(Text(self.label, FG))
        yield PromptInput(self.value, select_on_focus=False, compact=True)
        yield Static(Text().append("⏎", BLUE).append(" ok", DIM).append(" · ", DARK3)
                     .append("esc", BLUE).append(" cancel", DIM))

    def on_mount(self):
        for kb in self.screen.query(KeyBar):  # both dock at the bottom: the prompt takes the key bar's place
            kb.display = False
        self.query_one(PromptInput).focus()

    def finish(self, value):
        scr = self.screen
        self.remove()
        for kb in scr.query(KeyBar):
            kb.display = True
        for t in scr.query(DataTable):
            t.focus()
            break
        self.on_done(value)
