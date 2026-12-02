"""The hub's colours: the Tokyo Night palette, in one place.

`P` holds the palette. `THEME` registers it with Textual, so CSS can use
`$tn-<name>` variables (for example `$tn-border`). Rich text in the code uses
the same values through the constants in autorun.ui.
"""

from textual.theme import Theme

P = {
    "bg": "#1a1b26", "bg_dark": "#16161e", "bg_highlight": "#292e42", "selection": "#283457",
    "fg": "#c0caf5", "fg_dark": "#a9b1d6", "comment": "#565f89", "dark3": "#545c7e", "border": "#3b4261",
    "blue": "#7aa2f7", "cyan": "#7dcfff", "blue1": "#2ac3de", "magenta": "#bb9af7", "purple": "#9d7cd8",
    "green": "#9ece6a", "teal": "#73daca", "yellow": "#e0af68", "orange": "#ff9e64", "red": "#f7768e",
}

THEME = Theme(
    name="autorun-tokyo-night", dark=True,
    primary=P["blue"], secondary=P["magenta"], accent=P["blue"], foreground=P["fg"],
    background=P["bg"], surface=P["bg"], panel=P["bg_dark"], boost=P["bg_highlight"],
    success=P["green"], warning=P["yellow"], error=P["red"],
    variables={f"tn-{k.replace('_', '-')}": v for k, v in P.items()} | {
        "block-cursor-background": P["selection"], "block-cursor-foreground": P["fg"],
        "block-cursor-text-style": "none",
        "block-cursor-blurred-background": P["selection"], "block-cursor-blurred-foreground": P["fg"],
        "block-cursor-blurred-text-style": "none", "input-selection-background": P["selection"],
        "footer-background": P["bg_dark"], "scrollbar": P["border"], "scrollbar-hover": P["dark3"],
        "scrollbar-background": P["bg"], "border": P["border"], "border-blurred": P["border"],
    },
)
