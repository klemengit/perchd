"""The hub's project folders as plain data: which ones it lists, in which order, and which are closed.

Standard library only, so hop's resident process can use it without the hub's heavy imports. The hub
(tui.AutorunApp.folder_rows) and hop's closed section (closed_rows) both derive their rows here.
"""

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

RECENT_DAYS = 14


def state_dir():
    """perchd's state dir, as core.dirs() gives it (without creating it)."""
    home = os.environ.get("PERCHD_HOME") or os.environ.get("AUTORUN_HOME")
    return Path(home) / "state" if home else Path.home() / ".local/state/perchd"


def ts(iso):
    """Epoch seconds of an ISO time (0 for None)."""
    return datetime.fromisoformat(iso).timestamp() if iso else 0.0


def is_home(path):
    """True for a home directory: this user's, or /home/NAME or /root on another machine."""
    return path == os.path.expanduser("~") or bool(re.fullmatch(r"/home/[^/]+|/root", path.rstrip("/")))


def folder_key(machine, path):
    """Hub key of a project folder: 'local:/path' or 'server1:/path'."""
    return f"{machine or 'local'}:{path}"


def folder_name(path):
    """Shown name of a project folder: its basename, or `~ (home)` for a home directory."""
    return "~ (home)" if is_home(path) else path.rstrip("/").rsplit("/", 1)[-1] or path


def host_of(machine):
    """hosts.toml name of an hc machine: 'local' for this computer, else the machine name."""
    return machine or "local"


def entry(folders, machine, path):
    """The remembered folder for (machine, path) in `folders` (key -> folder), added when missing."""
    key = folder_key(machine, path)
    f = folders.setdefault(key, {"key": key, "machine": machine, "path": path})
    f["name"] = folder_name(path)
    return f


def known(sp, status):
    """(host, project) registered for this folder's path on its machine, marked or not, else (None, None).
    `status`: host -> its `perchd status` (or None)."""
    if not sp:
        return None, None
    h = host_of(sp["machine"])
    st = status.get(h)
    p = next((x for x in (st or {}).get("projects", []) if x["path"] == sp["path"]), None)
    return (h, p) if p else (None, None)


def marked(sp, status):
    """(host, project) as `known`, only when it is marked for autorun."""
    h, p = known(sp, status)
    return (h, p) if p and p.get("marked", True) else (None, None)


def runs_of(st):
    """The run records in one host's `perchd status`; an older perchd sends only `running`."""
    st = st or {}
    return st["runs"] if "runs" in st else [st["running"]] if st.get("running") else []


def autorun_of(sp, status, online):
    """The running autorun record when it works on this folder's project, else None."""
    h, p = known(sp, status)  # a run started by hand may be on an unmarked project
    runs = runs_of(status.get(h)) if p and h in online else []
    return next((r for r in runs if r.get("project") == p["name"]), None)  # status is per host, so the host matches


def in_inbox(f, inbox_dirs):
    """True for a folder at or below one of `inbox_dirs` (its sessions are inbox rows)."""
    p = f["path"]
    return any(p == i or p.startswith(i.rstrip("/") + "/") for i in inbox_dirs)


def exists(path):
    """A folder on this machine is still there (tests replace this: their folders are made up)."""
    return os.path.isdir(path)


def folder_rows(folders, live, status, online, recent_days=RECENT_DAYS):
    """Remembered folders with live state and `visible`; live waiting first, then working, idle, closed;
    newest session first in each.

    `folders`: key -> remembered folder (hub.json; folders of marked projects are added to it),
    `live`: key -> live folder from hc, `status`: host -> `perchd status` or None, `online`: hosts that answered.

    Visible: live, or active in the last `recent_days` days and not forgotten since. A home folder only
    with a Claude session there (live, or a recent transcript), since shells start in ~. A folder marked for
    autorun is always visible, also when only unattended runs worked there.
    """
    out = []
    for h, st in status.items():
        for p in (st or {}).get("projects", []):
            if p.get("marked", True) and not p.get("archived"):
                entry(folders, None if h == "local" else h, p["path"])
    cutoff = datetime.now(timezone.utc).timestamp() - recent_days * 86400
    alias = {}  # key of a symlinked local folder -> key of the remembered folder it points to
    for key, f in folders.items():
        if not f.get("machine") and not live.get(key):
            real = os.path.realpath(f["path"])
            target = next((k for k, o in folders.items() if k != key and not o.get("machine") and o["path"] == real), None)
            if target:
                alias[key] = target
    for key, f in folders.items():
        lf = live.get(key)
        if not lf and not f.get("machine") and not exists(f["path"]):
            continue  # a folder on this machine that is gone (moved or deleted): nothing to open there
        if key in alias:
            continue  # ~/x -> /data/x: listed once, under the real path
        times = [f.get("last_seen"), f.get("last_activity")]
        for a, t in alias.items():
            if t == key:
                times += [folders[a].get("last_seen"), folders[a].get("last_activity")]
        seen = max(filter(None, times), default=None, key=ts)
        if lf:
            vis = bool(lf["agents"]) or not is_home(f["path"]) or bool(f.get("last_activity"))
        else:
            vis = (ts(seen) >= cutoff and not (f.get("forgotten") and ts(f["forgotten"]) >= ts(seen))
                   and (bool(f.get("last_activity")) or not is_home(f["path"])))
        run = autorun_of(f, status, online)
        vis = vis or marked(f, status)[1] is not None
        out.append({**f, "seen": seen, "visible": vis or bool(run), "agents": lf["agents"] if lf else None,
                    "autorun": run, "forgotten": None if lf or vis or run else f.get("forgotten")})

    def rank(s):
        # inside each group: the newest session activity first, folders without a session last
        ag, act = s["agents"], -ts(s.get("last_activity"))
        if ag is None and not s["autorun"]:
            return (4, act, -ts(s["seen"]), s["name"].lower())
        st = {a["state"] for a in ag or []}  # a running autorun counts as working
        return (0 if "waiting" in st else 1 if "working" in st or s["autorun"] else 2 if ag else 3,
                act, 0, s["name"].lower())
    return sorted(out, key=rank)


# ---------------------------------------------------------------- hop's closed section
def read_state():
    """(tui_cache.json, hub.json) as the hub last wrote them; None for the cache when there is none."""
    def load(name):
        try:
            return json.loads((state_dir() / name).read_text())
        except (OSError, ValueError):
            return None
    return load("tui_cache.json"), load("hub.json") or {}


def under(cwd, path):
    return cwd == path or cwd.startswith(path.rstrip("/") + "/")


def closed_rows(cache, mem, live_cwds, recent_days=RECENT_DAYS):
    """The folders the hub's projects screen lists that have no live terminal: [{machine, host, name, path, seen}].

    `cache`: tui_cache.json, `mem`: hub.json, `live_cwds`: (machine, cwd) of every live terminal hop lists
    (fresher than the cache). Shown like the hub's home screen by default: visible rows only, inbox folders
    left out. A folder counts as live when a live terminal's cwd is in it, or an autorun runs there.
    Grouped by machine (local first, then by name), newest activity first.
    """
    status = {h: st for h, st in (cache.get("status") or {}).items()}
    online = [h for h, st in status.items() if st]
    folders = {k: dict(v) for k, v in (mem.get("folders") or {}).items()}
    rows = folder_rows(folders, cache.get("folders") or {}, status, online, recent_days)
    inbox = cache.get("inbox") or {}
    out = []
    for sp in rows:
        if not sp["visible"] or sp["autorun"]:
            continue
        if in_inbox(sp, (inbox.get(host_of(sp["machine"])) or {}).get("folders", [])):
            continue
        if any(m == sp["machine"] and under(c, sp["path"]) for m, c in live_cwds if c):
            continue
        out.append({"machine": sp["machine"], "host": host_of(sp["machine"]), "name": sp["name"],
                    "label": sp["name"], "path": sp["path"], "seen": sp["seen"]})
    out.sort(key=lambda r: (r["machine"] is not None, r["machine"] or "", -ts(r["seen"])))
    return out
