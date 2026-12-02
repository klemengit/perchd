"""Edits of the hc-tui layout document, ported from the hc-tui source.

hc-tui keeps its layout in the core document `hc-tui` (schema 1). The hub
writes it the way hc-tui does, so hc-tui shows the result:

- focus: `operations/edit.rs` `Change::Focus` after `rebase::canonical` and
  `rebase::merge`;
- new tab in a space and new space: `app/creation.rs` (`creation_in`,
  `workspace_creation_on_machine`) and `operations/rpc.rs` (`Action::Create`).

Only the fields hc-tui itself writes are changed; every other field of the
document is kept as read. Keys:

- space: `space:<len>:<herdr.space label>`, tab: `<space>/tab:<len>:<herdr.tab>`
  (`project.rs` `space_of`, `tab_key_of`);
- document keys add the machine: `<len(machine)>:<machine>/<local key>`
  (`project.rs` `layout_key`), "" for this computer.
"""

import os
import secrets

DEFAULT_TAB = "tab:!default"


def identity(kind, raw):
    """`kind:len:raw`, hc-tui's length-prefixed id."""
    return f"{kind}:{len(raw)}:{raw}"


def layout_key(machine, local):
    """Document key of a space or tab: the machine name, length-prefixed, then the local key."""
    m = machine or ""
    return f"{len(m)}:{m}/{local}"


def local_key(key):
    """The local part of a document key (None when it is not one)."""
    n, _, tail = key.partition(":")
    if not n.isdigit() or len(tail) < int(n):
        return None
    rest = tail[int(n):]
    return rest[1:] if rest.startswith("/") else None


def machine_of(address):
    """`server1/t8` -> 'server1', `t8` -> None."""
    return address.split("/", 1)[0] if "/" in address else None


def opaque_id():
    """16 random bytes as 32 hex digits (creation.rs `opaque_id`)."""
    return secrets.token_hex(16)


def suggested_name(cwd):
    """creation.rs `suggested_name`: basename, `~` for $HOME, else 'workspace'."""
    home = os.environ.get("HOME", "")
    if home and home == cwd:
        return "~"
    return cwd.rstrip("/").rsplit("/", 1)[-1] or "workspace"


def tab_of(term):
    """Local tab key of a labelled terminal (space key + tab key)."""
    labels = term.get("labels") or {}
    tab = labels.get("herdr.tab")
    return identity("space", labels["herdr.space"]) + "/" + (identity("tab", tab) if tab is not None else DEFAULT_TAB)


# ------------------------------------------------------------------ trees
def pane(t):
    return {"type": "pane", "terminal": t}


def split(a, b, vertical=False, ratio=0.5):
    return {"type": "split", "vertical": vertical, "ratio": ratio, "first": a, "second": b}


def terminals(tree):
    if tree is None:
        return []
    if tree.get("type") == "pane":
        return [tree["terminal"]]
    return terminals(tree["first"]) + terminals(tree["second"])


def valid(tree):
    seen = set()

    def visit(t, depth):
        if depth > 64 or not isinstance(t, dict):
            return False
        if t.get("type") == "pane":
            ok = bool(t.get("terminal")) and t["terminal"] not in seen
            seen.add(t.get("terminal"))
            return ok
        r = t.get("ratio")
        return (t.get("type") == "split" and isinstance(r, (int, float)) and 0 < r < 1
                and visit(t.get("first"), depth + 1) and visit(t.get("second"), depth + 1))
    return visit(tree, 0)


def retain(tree, keep):
    if tree is None:
        return None
    if tree["type"] == "pane":
        return tree if keep(tree["terminal"]) else None
    a, b = retain(tree["first"], keep), retain(tree["second"], keep)
    if a is not None and b is not None:
        return {**tree, "first": a, "second": b}
    return a if a is not None else b


def balanced(ts, vertical=False):
    if not ts:
        return None
    if len(ts) == 1:
        return pane(ts[0])
    mid = len(ts) // 2
    return split(balanced(ts[:mid], vertical), balanced(ts[mid:], vertical), vertical, mid / len(ts))


# ------------------------------------------------------------------ document
class DocError(Exception):
    """The document cannot be edited the way hc-tui would."""


def decode(value):
    """Validate like structure/mod.rs `Document::decode`; null is the empty schema-1 document."""
    if value is None:
        return {"schema": 1}
    if not isinstance(value, dict) or value.get("schema") != 1:
        raise DocError("unsupported hc-tui layout schema")
    for tab in (value.get("tabs") or {}).values():
        if tab.get("root") is not None and not valid(tab["root"]):
            raise DocError("invalid hc-tui layout tree")
    for a in (value.get("adoptions") or {}).values():
        if not a.get("space") or any(not v for v in (a.get("tabs") or {}).values()):
            raise DocError("invalid adoption identity")
    return value


def canonical(doc, tab, space):
    """rebase.rs `canonical`: follow adoption redirects for (tab, space)."""
    adoptions = doc.get("adoptions") or {}
    for _ in range(16):
        a = adoptions.get(space)
        if a is None:
            break
        local = identity("space", a["space"])
        space = layout_key(a.get("machine"), local)
        raw = (a.get("tabs") or {}).get(tab)
        if raw is not None:
            tab = layout_key(a.get("machine"), f"{local}/{identity('tab', raw)}")
    return tab, space


def merge(doc, fallback, incarnations, stored):
    """rebase.rs `merge`: the stored root plus fallback members it lacks."""
    closed = doc.get("closed") or {}
    keep = lambda t: t not in closed or incarnations.get(t, 0) > closed[t]
    fallback = retain(fallback, keep)
    root = stored if stored is not None else fallback
    if root is None:
        raise DocError("pane no longer exists")
    present = terminals(root)
    missing = [t for t in terminals(fallback) if t not in present]
    if missing:
        root = split(root, balanced(missing), False, 0.5)
    if not valid(root):
        root = balanced(terminals(root))
        if root is None:
            raise DocError("invalid layout")
    return root


def apply_focus(doc, tab, space, fallback, incarnations, terminal):
    """edit.rs `Edit::apply` with `Change::Focus(terminal)`."""
    tab, space = canonical(doc, tab, space)
    tabs = doc.setdefault("tabs", {})
    entry = tabs.get(tab) or {}
    root = merge(doc, fallback, incarnations, entry.get("root"))
    if terminal not in terminals(root):
        raise DocError("pane no longer exists")
    entry["root"] = root
    if entry.get("zoomed") is not None:
        entry["zoomed"] = terminal
    _focus(doc, entry, tab, space, terminal)


def apply_new_tab(doc, tab, space, terminal, name=""):
    """edit.rs `Edit::apply` with `Change::NewTab`; returns the canonical (tab, space)."""
    tab, space = canonical(doc, tab, space)
    entry = doc.setdefault("tabs", {}).get(tab) or {}
    entry["root"] = pane(terminal)
    entry["name"] = name
    _focus(doc, entry, tab, space, terminal)
    return tab, space


def _focus(doc, entry, tab, space, terminal):
    if entry.get("focused") != terminal:
        if entry.get("focused") is not None:
            entry["previous"] = entry["focused"]
        else:
            entry.pop("previous", None)
    entry["focused"] = terminal
    doc["tabs"][tab] = entry
    doc["focus"] = terminal
    doc.setdefault("active", {})[space] = tab


def check_new_tab(doc, tab, space):
    """rpc.rs `validate_creation` for a new tab: its identity must be unused."""
    tab, _ = canonical(doc, tab, space)
    if (doc.get("tabs") or {}).get(tab, {}).get("root") is not None:
        raise DocError("new tab identity already exists")
    apply_new_tab(_copy(doc), tab, space, "pending-created-terminal")


def _copy(doc):
    import json
    return json.loads(json.dumps(doc))


def add_order(doc, space, order, tab):
    """rpc.rs Create for a NewTab: the space's tab order gets `order` and then the new tab."""
    cur = doc.setdefault("order", {}).setdefault(space, list(order))
    for i in order:
        if i not in cur:
            cur.append(i)
    lk = local_key(tab)
    if lk is None:
        raise DocError("invalid tab identity")
    if lk not in cur:
        cur.append(lk)


# ------------------------------------------------------------------ membership
def space_members(inventory, machine, raw_space):
    """Live terminals of one space on one machine, in hc-tui's fallback order."""
    ts = [t for t in inventory if machine_of(t["address"]) == machine
          and (t.get("labels") or {}).get("herdr.space") == raw_space and t.get("state") != "finished"]
    return sorted(ts, key=lambda t: (t.get("created_ms") or 0, term_num(t["address"]), t["address"]))


def term_num(address):
    """project.rs `term_num`: the decimal number after `t`, else the largest value."""
    tid = address.rsplit("/", 1)[-1]
    return int(tid[1:]) if tid.startswith("t") and tid[1:].isdigit() else 2**64 - 1


def tab_order(members):
    """Distinct local tab keys of a space's members, first appearance first."""
    out = []
    for t in members:
        k = tab_of(t)
        if k not in out:
            out.append(k)
    return out
