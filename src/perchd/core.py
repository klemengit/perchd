"""Scheduler core: config, usage sampling, run decisions and the runner.

Accounts are named by email everywhere (allowances, project pins, usage samples,
runs), because cswap numbers differ per machine. The local cswap number is
looked up only when `cswap run` starts. Older files keyed by number are read
with this machine's numbering and rewritten by email (`migrate`).

All days and clock times (the run window, "today", the budget days) are in
ONE time zone, config `timezone` (default: this machine's zone), on every host:
servers often run in UTC, so set it in each host's config. Stored times are ISO with their offset.
"""

import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

import tomli_w

DEFAULTS = {
    "start_time": "17:00", "end_time": "07:00", "allowance_curve": [5, 5, 5, 5, 5, 25, 50],
    "max_5h_pct": 80.0, "max_7d_pct": 95.0, "max_minutes": 0, "paused": False,
    "claude_cmd": "claude", "cswap_cmd": "cswap", "timezone": "",
    "inbox": [], "agy_cmd": "agy", "agy_enabled": True, "max_parallel_runs": 2,
}
# Defaults of the old `autorun` releases; a migrated config keeps them unless it set its own.
LEGACY_DEFAULTS = {"timezone": "Europe/Ljubljana", "inbox": ["~/assistant"]}
PROJECT_DEFAULTS = {
    "roadmap": "ROADMAP.md", "priority": 50, "enabled": True, "paused": False, "archived": False, "marked": True,
    "claude_args": ["--dangerously-skip-permissions"], "account": "auto",
    "agy_args": ["--dangerously-skip-permissions"],
}
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
OLD_KEYS = ("daily_cap_pct", "caps")  # replaced by allowance_curve and [allowance]; kept in the file, never used
DEFAULT_PROMPT = (
    "You are running unattended. Continue this project: find its plan the way the "
    "project keeps it (CLAUDE.md, AGENTS.md, AUTORUN.md, a roadmap or plan file, open "
    "issues, OpenSpec changes). Do the next step, run the project's checks, and commit "
    "locally with a short message. Then go on to the following step, and keep going "
    "until the plan is done. Never git push. If you need a decision from the user, "
    "write the reason to .perchd/BLOCKED and stop."
)
SHARED_RULE = (
    "Others may work on this project too. Before you choose a step, look at origin (git fetch is "
    "done): remote branches, open pull requests and issue assignees (use gh if it is available), "
    "and recent commits by others. Skip any item that already has a remote branch, an open pull "
    "request, an issue assigned to someone else, or recent commits by someone else, and take the "
    "next free one. If nothing is free, write that to .perchd/BLOCKED and stop."
)
DONE_RULE = (
    "If every step of the plan is finished and nothing is left to do, write one line that says so to "
    ".perchd/DONE (not to .perchd/BLOCKED) and stop. No more runs start until the plan or the code changes."
)
DONE_FILE = ".perchd/DONE"
BLOCKED_FILES = (".perchd/BLOCKED", ".autorun/BLOCKED")
CACHE_S = 60
WATCH_S = 300  # the watchdog checks usage this often during a run
PARALLEL_WATCH_S = 120  # and this often while more than one run is going
MAX_PARALLEL = 5  # the largest max_parallel_runs that `set` and the hub accept
RESET_MARGIN_S = 900  # no run starts this close to an account's weekly reset
BOX = re.compile(r"^\s*[-*] \[([ xX])\]", re.M)


def dirs():
    """Return (config_dir, state_dir), relocated under $PERCHD_HOME if set ($AUTORUN_HOME still works)."""
    home = os.environ.get("PERCHD_HOME") or os.environ.get("AUTORUN_HOME")
    if home:
        return Path(home) / "config", Path(home) / "state"
    return Path.home() / ".config/perchd", Path.home() / ".local/state/perchd"


def migrate_home():
    """Move ~/.config/autorun and ~/.local/state/autorun to their perchd places, once.

    Each old folder is left with a one-line README that points to the new one.
    A moved config.toml gets the old defaults it relied on (time zone, inbox)
    written into it. Returns ["OLD -> NEW", ...] for what moved.
    """
    if os.environ.get("PERCHD_HOME") or os.environ.get("AUTORUN_HOME"):
        return []
    moved = []
    for old, new in zip((Path.home() / ".config/autorun", Path.home() / ".local/state/autorun"), dirs()):
        if not old.is_dir() or new.exists() or (old / "README").exists():
            continue
        new.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old), str(new))
        old.mkdir()
        (old / "README").write_text(f"autorun is now perchd: this folder moved to {new}\n")
        moved.append(f"{old} -> {new}")
        cfg_file = new / "config.toml"
        if cfg_file.exists():
            raw = tomllib.loads(cfg_file.read_text())
            keep = {k: v for k, v in LEGACY_DEFAULTS.items() if k not in raw}
            if keep:
                cfg_file.write_text(tomli_w.dumps({**keep, **raw}))
    return moved


def state(*parts):
    """Return a path inside the state dir, creating the dir."""
    d = dirs()[1]
    d.mkdir(parents=True, exist_ok=True)
    return d.joinpath(*parts)


@contextlib.contextmanager
def _flock(name):
    """Hold the exclusive lock of state file `name` (waits for it)."""
    with open(state(name), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _write(path, text):
    """Write `text` to `path` atomically: a reader never sees half a file."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def load_config():
    """Read config.toml merged over the defaults."""
    p = dirs()[0] / "config.toml"
    raw = tomllib.loads(p.read_text()) if p.exists() else {}
    cfg = {**DEFAULTS, **raw}
    cfg["projects"] = {n: {**PROJECT_DEFAULTS, **v} for n, v in raw.get("projects", {}).items()}
    for p in cfg["projects"].values():
        fold_enabled(p)
    return cfg


def fold_enabled(p):
    """Fold the old `enabled` switch of project `p` into `marked`, the one on/off switch of autorun.

    `enabled` stays in the config, always True, for older perchd versions that read it.
    """
    if not p["enabled"]:
        p["marked"], p["enabled"] = False, True


_zone = None


def zone(cfg=None):
    """The time zone of all days and clock times (config `timezone`), never the machine's own."""
    global _zone
    if cfg is not None:
        return ZoneInfo(cfg.get("timezone") or local_zone())
    if _zone is None:
        _zone = zone(load_config())
    return _zone


def local_zone():
    """This machine's IANA zone name (TZ, /etc/timezone or the /etc/localtime link), else UTC."""
    tz = os.environ.get("TZ", "").lstrip(":")
    if tz and "/" in tz:
        return tz
    try:
        return Path("/etc/timezone").read_text().strip() or "UTC"
    except OSError:
        pass
    link = os.path.realpath("/etc/localtime")
    return link.split("zoneinfo/", 1)[1] if "zoneinfo/" in link else "UTC"


def now(cfg=None):
    """Current time in the configured zone."""
    return datetime.now(zone(cfg))


def day_of(iso, cfg=None):
    """Date (ISO) of an ISO time in the configured zone."""
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(zone(cfg)).date().isoformat()


def save_config(cfg):
    """Write config.toml, dropping values equal to the defaults."""
    out = {k: v for k, v in cfg.items() if k != "projects" and DEFAULTS.get(k) != v}
    out["projects"] = {n: {k: v for k, v in p.items() if PROJECT_DEFAULTS.get(k) != v}
                       for n, p in cfg["projects"].items()}
    p = dirs()[0] / "config.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    from perchd import examples
    p.write_text(examples.reference(examples.CONFIG) + tomli_w.dumps(out))  # comments are lost, so rewrite the list


def parse_value(s):
    """Parse a CLI value as JSON (numbers, booleans, lists), else keep the string."""
    try:
        return json.loads(s)
    except ValueError:
        return s


def jsonl(path, since=None):
    """Read a JSON-lines file, skipping broken lines (and, with `since`, older usage samples)."""
    if not path.exists():
        return []
    out = []
    pre = (date.fromisoformat(since) - timedelta(days=1)).isoformat() if since else None
    for line in path.read_text().splitlines():
        i = line.find('"ts"') if pre else -1
        if pre and i >= 0 and line[line.find('"', i + 4) + 1:][:10] < pre:  # skip old lines unparsed
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def append(path, rec):
    """Append one record to a JSON-lines file."""
    with open(path, "a") as f:
        f.write(json.dumps(rec) + "\n")


# ---------------------------------------------------------------- PATH
_path_done = False


def ensure_path(cfg, full=False, need=()):
    """Give perchd the user's PATH when it starts without it (ssh, systemd).

    Ask the user's interactive login shell for its PATH (it includes ~/.bashrc
    additions such as mise or ~/.cargo/bin) and append the folders not yet on
    PATH; without an answer, add ~/.local/bin. Only when cswap, claude or a
    command named in `need` (config keys, e.g. "agy_cmd") is missing, unless
    `full` (a run: its tools, e.g. cargo or node, need it too).
    """
    global _path_done
    if _path_done or not full and all(shutil.which(cfg[k]) for k in ("cswap_cmd", "claude_cmd", *need)):
        return
    _path_done = True
    shell = os.environ.get("SHELL") or "/bin/bash"
    extra = [str(Path.home() / ".local" / "bin")]
    try:
        out = subprocess.run([shell, "-ilc", 'printf "\\n__PERCHD_PATH=%s\\n" "$PATH"'], capture_output=True,
                             text=True, timeout=10, stdin=subprocess.DEVNULL).stdout
        line = next((x for x in out.splitlines() if x.startswith("__PERCHD_PATH=")), "")
        extra = line.split("=", 1)[1].split(os.pathsep) if line else extra
    except (OSError, subprocess.SubprocessError):
        pass
    path = os.environ.get("PATH", "").split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(path + [d for d in extra if d and d not in path])


# ---------------------------------------------------------------- usage
def sample(cfg, force=False):
    """Return current usage per account; call cswap at most every CACHE_S seconds.

    A fresh call is appended to usage.jsonl. The result maps the account
    email to number (this machine's cswap number), alias, h5, h5_reset, d7,
    d7_reset and expected pace.
    """
    cache = state("cswap_cache.json")
    if not force and cache.exists() and time.time() - cache.stat().st_mtime < CACHE_S:
        c = json.loads(cache.read_text())
        if all(not k.isdigit() for k in c):  # an older cache keyed by number is refreshed
            return c
    ensure_path(cfg)
    try:
        out = subprocess.run([cfg["cswap_cmd"], "list", "--json"], capture_output=True,
                             text=True, timeout=30).stdout
        data = json.loads(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        c = json.loads(cache.read_text()) if cache.exists() else {}
        return {k: v for k, v in c.items() if not k.isdigit()}
    accs = {}
    for a in data.get("accounts", []):
        u = a.get("usage") or {}
        h5, d7 = u.get("fiveHour") or {}, u.get("sevenDay") or {}
        accs[a.get("email") or str(a["number"])] = {
            "number": str(a["number"]), "email": a.get("email", "?"), "h5": h5.get("pct"), "h5_reset": h5.get("resetsAt"),
            "d7": d7.get("pct"), "d7_reset": d7.get("resetsAt"), "expected": d7.get("expectedPct"),
            "alias": a.get("alias", ""), "disabled": bool(a.get("disabled")),
            "usage_status": a.get("usageStatus", "?"),
        }
    _write(cache, json.dumps(accs))
    append(state("usage.jsonl"), {"ts": now(cfg).isoformat(timespec="seconds"),
                                   "acc": {n: {k: v[k] for k in ("h5", "d7", "d7_reset")}
                                           for n, v in accs.items()}})
    return accs


def num2email():
    """This machine's cswap number -> email, from the last cswap call."""
    p = state("cswap_cache.json")
    try:
        c = json.loads(p.read_text())
    except (OSError, ValueError):
        return {}
    return {v["number"]: k for k, v in c.items() if not k.isdigit() and "number" in v}


def by_email(key, n2e=None):
    """An account key as email: a number is read with this machine's numbering."""
    key = str(key)
    if key == "auto" or not key.isdigit():
        return key
    return (n2e if n2e is not None else num2email()).get(key, key)


def migrate(cfg, accs):
    """Rewrite allowances and project pins keyed by cswap number to emails (this machine's numbering).

    Returns True when the config changed (the caller saves it).
    """
    n2e = {a["number"]: e for e, a in accs.items()}
    changed = False
    for k in [k for k in cfg.get("allowance", {}) if k.isdigit() and k in n2e]:
        cfg["allowance"].setdefault(n2e[k], {}).update(cfg["allowance"].pop(k))
        changed = True
    for p in cfg["projects"].values():
        a = str(p.get("account", "auto"))
        if a.isdigit() and a in n2e:
            p["account"] = n2e[a]
            changed = True
    return changed


def samples_since(day):
    """Return usage samples grouped by local date, from date `day` (ISO) on (accounts by email)."""
    out, n2e = {}, num2email()
    for s in jsonl(state("usage.jsonl"), since=day):
        if any(k.isdigit() for k in s["acc"]):
            s = {**s, "acc": {by_email(k, n2e): v for k, v in s["acc"].items()}}
        d = day_of(s["ts"])
        if d >= day:
            out.setdefault(d, []).append(s)
    return out


def today_samples(t=None):
    """Return today's usage samples (today in the configured zone)."""
    day = (t or now()).date().isoformat()
    return samples_since(day).get(day, [])


def _ts(iso):
    return datetime.fromisoformat(iso).timestamp() if iso else 0.0


def spend_today(num, samples):
    """Today's increase of the account's 7-day %, summed over weekly-reset segments.

    A jump of the 7-day reset time by more than an hour starts a new segment;
    after a reset the usage starts from 0, so that segment counts from 0.
    """
    pts = [s["acc"][num] for s in samples if s["acc"].get(num, {}).get("d7") is not None]
    if not pts:
        return 0.0
    total, base, last, reset = 0.0, pts[0]["d7"], pts[0]["d7"], _ts(pts[0]["d7_reset"])
    for p in pts[1:]:
        if abs(_ts(p["d7_reset"]) - reset) > 3600:
            total += max(0.0, last - base)
            base, reset = 0.0, _ts(p["d7_reset"])
        last = p["d7"]
    return round(total + max(0.0, last - base), 2)


# ---------------------------------------------------------------- projects / runs
def progress(proj):
    """Return (done, total) roadmap checkboxes."""
    p = Path(proj["path"]) / proj["roadmap"]
    boxes = BOX.findall(p.read_text()) if p.exists() else []
    return sum(b != " " for b in boxes), len(boxes)


def blocked(proj):
    """Return the text of .perchd/BLOCKED (or the old .autorun/BLOCKED), or None."""
    for f in BLOCKED_FILES:
        p = Path(proj["path"]) / f
        if p.exists():
            return p.read_text().strip() or "blocked"
    return None


def _git(path, *args, timeout=10):
    """Run git in `path`; return (returncode, stdout, stderr). A missing git or a timeout gives code 1."""
    try:
        r = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, "", str(e)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def sync_repo(path):
    """Bring the project's git copy up to date with its upstream before a run: (ok, note).

    Not ok (the run must not start) with uncommitted tracked changes, with local and
    upstream commits both new, or when the fast-forward fails. A failed fetch is ok.
    """
    if _git(path, "rev-parse", "--is-inside-work-tree")[1] != "true":
        return True, "not a git repo"
    if _git(path, "fetch", "--quiet", timeout=60)[0]:
        return True, "not synced: fetch failed"
    if _git(path, "rev-parse", "--abbrev-ref", "@{u}")[0]:
        return True, "no upstream"
    if _git(path, "status", "--porcelain", "--untracked-files=no")[1]:
        return False, "needs sync: uncommitted changes"
    code, out, _ = _git(path, "rev-list", "--left-right", "--count", "HEAD...@{u}")
    try:
        ahead, behind = map(int, out.split())
    except ValueError:
        return True, "not synced: cannot compare with upstream"
    if not behind:
        return True, f"ahead {ahead}" if ahead else ""
    if ahead:
        return False, f"needs sync: {ahead} ahead, {behind} behind origin"
    code, _, err = _git(path, "merge", "--ff-only", "@{u}", timeout=60)
    if code:
        return False, "needs sync: " + (err.splitlines() or ["merge failed"])[0]
    return True, f"pulled {behind} commit{'s' if behind != 1 else ''}"


def _plan_mark(proj):
    """The commit and the roadmap's change time of a project: when either differs, there may be new work."""
    f = Path(proj["path"]) / proj["roadmap"]
    return [_git(proj["path"], "rev-parse", "HEAD")[1], f.stat().st_mtime if f.is_file() else 0]


def _finished():
    """Return {project path: {"text", "at", "mark"}} of projects whose last run found nothing left to do."""
    try:
        return json.loads(state("finished.json").read_text())
    except (OSError, ValueError):
        return {}


def finished(proj):
    """Return what the run wrote to .perchd/DONE, or None once the plan or the code changed since."""
    d = _finished().get(proj["path"])
    return d["text"] if d and d["mark"] == _plan_mark(proj) else None


def take_done(proj):
    """After a run: move .perchd/DONE into the state, or forget an older one. A blocked project is not done."""
    f = Path(proj["path"]) / DONE_FILE
    text = f.read_text().strip() or "nothing left to do" if f.exists() else None
    f.unlink(missing_ok=True)
    with _flock("finished.lock"):
        d = _finished()
        old = d.pop(proj["path"], None)
        if text and not blocked(proj):
            d[proj["path"]] = {"text": text, "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                               "mark": _plan_mark(proj)}
        elif old is None:
            return
        _write(state("finished.json"), json.dumps(d))


def needs_sync():
    """Return {project: {"reason", "at"}} of projects the last tick could not sync."""
    try:
        return json.loads(state("needs_sync.json").read_text())
    except (OSError, ValueError):
        return {}


def mark_sync(name, reason=None):
    """Record why `name` needs a sync (`reason`), or clear its mark (None)."""
    with _flock("needs_sync.lock"):
        d = needs_sync()
        if reason is None:
            if d.pop(name, None) is None:
                return
        else:
            d[name] = {"reason": reason, "at": datetime.now().astimezone().isoformat(timespec="seconds")}
        _write(state("needs_sync.json"), json.dumps(d))


def unblock(name):
    """Delete the BLOCKED files of project `name` and its needs-sync mark (KeyError when unknown)."""
    p = load_config()["projects"][name]
    for f in BLOCKED_FILES:
        (Path(p["path"]) / f).unlink(missing_ok=True)
    mark_sync(name)


def _notes(f=None):
    """Return the stored answers {project: text} read from file `f` (default: the state file)."""
    try:
        return json.loads((f or state("pending_notes.json")).read_text())
    except (OSError, ValueError):
        return {}


def _edit_notes(change):
    """Apply `change(dict)` to the stored answers under a lock and write the file atomically."""
    with open(state("pending_notes.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        d = _notes()
        out = change(d)
        f = state("pending_notes.json")
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(d))
        os.replace(tmp, f)
    return out


def pending_note(name):
    """The answer stored for the next run of `name`, or None."""
    return _notes().get(name)


def store_note(name, text):
    """Keep `text` for the next run of `name`, after an answer still waiting there (nothing is lost)."""
    _edit_notes(lambda d: d.__setitem__(name, d[name] + "\n\n" + text if d.get(name) else text))


def take_note(name):
    """Remove and return the stored answer of `name` ('' if none)."""
    return _edit_notes(lambda d: d.pop(name, "")) or ""


def runs(project=None, day=None):
    """Return recorded runs, optionally filtered by project and start date (accounts by email)."""
    n2e = num2email()
    return [{**r, "account": by_email(r.get("account", "?"), n2e)} for r in jsonl(state("runs.jsonl"))
            if (project is None or r["project"] == project) and (day is None or day_of(r["start"]) == day)]


def _run_file(name, ext):
    """state/runs/<project><ext>: the lock, record (.json) and stop request (.stop) of a project's run."""
    d = state("runs")
    d.mkdir(exist_ok=True)
    return d / (quote(name, safe="") + ext)


def _held(lock):
    """True if another open file holds the lock of `lock`."""
    with open(lock, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def _read_record(path, name):
    """The run record in `path`, or {"project": name} when there is none to read."""
    try:
        return {"project": name, **json.loads(path.read_text())}
    except (OSError, ValueError, TypeError):
        return {"project": name}


def _runs():
    """`runs_now` for a caller that holds runs.lock."""
    out = []
    if _held(state("run.lock")):  # a run started by an older perchd: one lock and record for the machine
        out.append({**_read_record(state("running.json"), "?"), "legacy": True})
    d = state("runs")
    out += [_read_record(f.with_suffix(".json"), unquote(f.stem)) for f in sorted(d.glob("*.lock")) if _held(f)]
    return sorted(out, key=lambda r: r.get("started") or "")


def runs_now():
    """The records of the runs going on this machine, oldest first."""
    with _flock("runs.lock"):  # probing a lock takes it for a moment: never while a run is being admitted
        return _runs()


def running():
    """The oldest going run's record, or None."""
    return next(iter(runs_now()), None)


def max_runs(cfg):
    """How many runs may go at once on this machine (config `max_parallel_runs`, at least 1)."""
    n = cfg.get("max_parallel_runs")
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 1 else DEFAULTS["max_parallel_runs"]


def refusal(cfg, going, name=None):
    """Why no run (of project `name`, if given) may start next to the `going` ones, or None."""
    names = [str(r.get("project")) for r in going]
    if name in names:
        return f"already running {name}"
    if len(names) >= max_runs(cfg):
        return f"running: {', '.join(names)} (max_parallel_runs = {max_runs(cfg)})"
    return None


# ---------------------------------------------------------------- decisions
def _hm(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def window(cfg, now):
    """Return (inside, minutes until the window opens)."""
    t, a, b = now.hour * 60 + now.minute, _hm(cfg["start_time"]), _hm(cfg["end_time"])
    inside = a == b or (a <= t < b if a < b else t >= a or t < b)
    return inside, 0 if inside else (a - t) % 1440


def valid_curve(v):
    """True if `v` is a list of 7 non-negative numbers (an allowance curve)."""
    return (isinstance(v, list) and len(v) == 7
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0 for x in v))


def allowance_for(cfg, email, n):
    """Allowance (% of the weekly quota) of account `email` on day `n` (1..7) of its own week.

    Day 1 starts at the account's weekly reset. `[allowance."email"]` key "n"
    overrides the global `allowance_curve` for that day.
    """
    curve = cfg.get("allowance_curve")
    curve = curve if valid_curve(curve) else DEFAULTS["allowance_curve"]
    own = cfg.get("allowance", {}).get(email, {})
    return float(own.get(str(n), curve[n - 1]))


def day_index(a, day):
    """Day (1..7) of date `day` in the account's weekly window; None without a known reset."""
    ws = week_start(a)
    if ws is None:
        return None
    return min(max((day - ws).days + 1, 1), 7)


def week_start(a):
    """Local date of the first day of the account's current weekly window, or None."""
    if not a.get("d7_reset"):
        return None
    return (datetime.fromisoformat(a["d7_reset"]) - timedelta(days=7)).astimezone(zone()).date()


def allowed_so_far(cfg, email, a, today):
    """Sum of the allowances of days 1..N of the account's week, N = today's day index.

    Without a known week start, the allowance of day 1 alone.
    """
    n = day_index(a, today) or 1
    return round(sum(allowance_for(cfg, email, i) for i in range(1, n + 1)), 2)


def account_info(cfg, accs, samples, today=None, at=None):
    """Annotate accounts with today's spend, allowance so far, eligibility and the reason when not."""
    at = at or now()
    today = today or at.date()
    out = []
    for n, a in sorted(accs.items(), key=lambda x: int(x[1].get("number", 0))):
        di = day_index(a, today)
        sp, why, cap = spend_today(n, samples), None, allowance_for(cfg, n, di or 1)
        allowed = allowed_so_far(cfg, n, a, today)
        if a.get("disabled"):
            why = "disabled in cswap"
        elif a["d7"] is None:
            why = "no usage data"
        elif a["d7"] >= allowed:
            why = "weekly allowance so far reached"
        elif (a["h5"] or 0) >= cfg["max_5h_pct"]:
            why = "5h limit"
        elif a["d7"] >= cfg["max_7d_pct"]:
            why = "7d limit"
        elif a.get("d7_reset") and 0 <= _ts(a["d7_reset"]) - at.timestamp() < RESET_MARGIN_S:
            why = "weekly reset soon"
        out.append({**a, "email": n, "spend_today": sp, "cap": cap, "allowed": allowed,
                    "weekday": DAYS[today.weekday()], "day_index": di,
                    "eligible": why is None, "reason": why})
    return out


def budget(cfg, accs, today):
    """Per account: the 7 days of the current weekly window with allowance (per day and
    cumulative) and actual spend; `allowed` is the allowance so far, `week_used` the 7-day %."""
    out = []
    for n, a in sorted(accs.items(), key=lambda x: int(x[1].get("number", 0))):
        ws = week_start(a)
        if ws is None:
            continue
        by_day = samples_since(ws.isoformat())
        days, cum = [], 0.0
        for i in range(7):
            d = ws + timedelta(days=i)
            cap = allowance_for(cfg, n, i + 1)
            cum += cap
            days.append({"day": i + 1, "date": d.isoformat(), "weekday": DAYS[d.weekday()],
                         "cap": cap, "allowed": round(cum, 2), "today": d == today,
                         "past": d <= today, "spent": spend_today(n, by_day[d.isoformat()])
                         if d <= today and d.isoformat() in by_day else None})
        out.append({"number": a.get("number"), "email": n, "alias": a.get("alias", ""), "days": days,
                    "cap_sum": round(sum(d["cap"] for d in days), 2), "week_used": a["d7"],
                    "allowed": allowed_so_far(cfg, n, a, today), "reset": a["d7_reset"]})
    return out


def pick_account(infos):
    """Soonest weekly reset first (use it or lose it), then most headroom."""
    ok = [a for a in infos if a["eligible"]]
    ok.sort(key=lambda a: (_ts(a["d7_reset"]), a["d7"] - a["allowed"]))
    return ok[0] if ok else None


def project_state(p):
    """Return the state of one project, ignoring the global run lock.

    archived and off (not marked) projects are never scheduled; off projects
    can still be started with run-now.
    """
    done, total = progress(p)
    if p.get("archived"):
        return "archived"
    if blocked(p):
        return "blocked"
    if not p.get("marked", True):  # settings kept, never scheduled
        return "off"
    if p["paused"] or p["priority"] <= 0:
        return "paused"
    if total and done == total or finished(p):
        return "done"
    return "ready"


def ranked_projects(cfg, today, exclude=()):
    """Ready projects (not in `exclude`) ordered by runs_today / priority (ties: higher priority first)."""
    cands = [(len(runs(n, today)) / p["priority"], -p["priority"], n)
             for n, p in cfg["projects"].items() if project_state(p) == "ready" and n not in exclude]
    return [c[2] for c in sorted(cands)]


def decide(cfg, accs, now, only=None, ignore_window=False, exclude=(), scheduled=False):
    """Return (account_info or None, project or None, reason) for a tick now; `exclude` names are skipped.

    Running projects are skipped. `scheduled` with `only`: the timer picked that
    project, so it must still be ready, as when it picks one itself.
    """
    if cfg["paused"]:
        return None, None, "paused"
    going = runs_now()
    if why := refusal(cfg, going, only):
        return None, None, why
    exclude = {*exclude, *(r.get("project") for r in going)}
    inside, wait = window(cfg, now)
    if not inside and not ignore_window:
        return None, None, f"outside window, starts {cfg['start_time']} (in {wait // 60}h {wait % 60}m)"
    elig = [a for a in account_info(cfg, accs, today_samples(now), now.date(), now) if a["eligible"]]
    if not elig:
        return None, None, "no eligible account (allowance or limits reached)"
    if only:
        p = cfg["projects"].get(only)
        st = project_state(p) if p else "unknown"
        ok = st == "ready" if scheduled else st in ("ready", "paused", "off") or st == "done" and finished(p)
        if not ok:
            return None, None, f"project {only} is {st}"
        names = [only] * (only not in exclude)
    else:
        names = ranked_projects(cfg, now.date().isoformat(), exclude)
    if not names:
        return None, None, "no ready project"
    why = None
    for n in names:  # pick the project first, then an eligible account for it
        want = by_email(cfg["projects"][n]["account"])
        if want != "auto" and want not in accs:
            why = why or f"waiting: {n}: account {want} not on this machine"
            continue
        acc = pick_account(elig) if want == "auto" else next((a for a in elig if a["email"] == want), None)
        if acc:
            return acc, n, f"run {n} as {acc.get('alias') or acc['email']}"
    return None, None, why or "waiting: pinned account not eligible"


def can_start(name):
    """Decide now whether `perchd tick --project NAME` would start a run: (ok, reason).

    Same decision as the tick (fresh usage, window ignored). The git sync is not
    checked here (it needs the network). A refusal for no eligible account names
    the reasons of the accounts. `decide` and its status `decision` stay as they are.
    """
    cfg = load_config()
    accs = sample(cfg, force=True)
    acc, proj, why = decide(cfg, accs, now(cfg), name, True)
    if proj:
        return True, why
    if why.startswith("no eligible account"):
        reasons = sorted({a["reason"] for a in account_info(cfg, accs, today_samples(now(cfg)), now(cfg).date(), now(cfg))
                          if a["reason"]})
        if reasons:
            why = f"no eligible account ({', '.join(reasons)})"
    return False, why


# ---------------------------------------------------------------- runner
def _parse_result(text):
    """Return the last JSON object line in claude's output (cswap may print first)."""
    for line in reversed(text.splitlines()):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                pass
    return {}


def stop_reason(cfg, email, acc, a, manual=False):
    """Why a running session of account `email` must stop now, or None.

    `acc` is the account as it was at the start, `a` its fresh sample. A manual
    run (run-now) ignores the run window but not the allowance or the reset.
    """
    if not a or a.get("d7") is None:
        return None
    t, reset0 = now(cfg), _ts(acc.get("d7_reset"))
    if reset0 and (t.timestamp() >= reset0 or _ts(a.get("d7_reset")) - reset0 > 3600):
        return "weekly reset"
    if a["d7"] >= allowed_so_far(cfg, email, a, t.date()):
        return "cap"
    if (a["h5"] or 0) >= cfg["max_5h_pct"]:
        return "5h limit"
    if a["d7"] >= cfg["max_7d_pct"]:
        return "7d limit"
    if not manual and not window(cfg, t)[0]:
        return "window end"
    return None


def stop_run(name=None, wait=90):
    """Ask a going run (of project `name`; else the only one) to stop; wait until it has ended. Returns a message.

    Raises ValueError when several runs are going and no name is given.
    """
    going = runs_now()
    if not going:
        return "no run is going"
    names = [str(r.get("project")) for r in going]
    if not name and len(going) > 1:
        raise ValueError(f"running: {', '.join(names)}; give a project name")
    run = next((r for r in going if not name or r.get("project") == name), None)
    if not run:
        return (f"the running run is {names[0]}, not {name}" if len(names) == 1
                else f"{name} is not running; running: {', '.join(names)}")
    name = run.get("project")
    # an older perchd's run watches the machine-wide file
    stop = state("stop_request") if run.get("legacy") else _run_file(name, ".stop")
    stop.write_text(now(load_config()).isoformat(timespec="seconds"))
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if all(r.get("project") != name for r in runs_now()):
            return f"stopped {name}"
        time.sleep(1)
    return f"asked {name} to stop; it has not ended yet (an older perchd checks only every {WATCH_S // 60} min)"


def end_reason(rec):
    """Why a run record ended: `stopped` ("cap" shows as "allowance"), else blocked, else from the exit code."""
    if rec.get("stopped"):
        return "allowance" if rec["stopped"] == "cap" else rec["stopped"]
    code = rec.get("exit")
    return ("blocked" if rec.get("blocked") else "finished" if code == 0 else "time limit" if code == 124
            else "killed" if code in (143, -15) else f"failed (exit {code})")


def run_limits(cfg, run, a, t):
    """What stops the running run `run` of account sample `a`, from fresh numbers (None without a sample)."""
    if not a or a.get("d7") is None:
        return None
    out = {"d7": a["d7"], "allowed": allowed_so_far(cfg, run.get("account"), a, t.date()), "h5": a.get("h5") or 0,
           "max_5h": cfg["max_5h_pct"], "max_7d": cfg["max_7d_pct"]}
    if a.get("d7_reset"):
        out["reset"] = datetime.fromisoformat(a["d7_reset"]).astimezone(zone()).strftime("%a %H:%M")
    if "manual" in run:  # runs of older code do not say
        out["manual"] = run["manual"]
        if not run["manual"]:
            out["window_end"] = cfg["end_time"]
    return out


def run_progress(path, since):
    """Commits in the repo at `path` since `since` (ISO): {"commits": n, "last_ts": iso, "last": subject}, or {}."""
    try:
        r = subprocess.run(["git", "-C", path, "log", f"--since={since}", "--format=%cI%x09%s"],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return {}
    lines = r.stdout.splitlines() if r.returncode == 0 else []
    if not lines:
        return {}
    ts, _, subj = lines[0].partition("\t")
    return {"commits": len(lines), "last_ts": ts, "last": subj}


def _kill(proc, grace=30):
    """SIGTERM the run's process group, then SIGKILL what is left after `grace` seconds."""
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        end = time.monotonic() + wait
        while time.monotonic() < end:
            proc.poll()  # reap the leader so an empty group reads as gone
            try:
                os.killpg(proc.pid, 0)
            except ProcessLookupError:
                return proc.wait()
            time.sleep(0.2)
    return proc.wait()


def run_project(cfg, acc, name, manual=False, sync="", note=""):
    """Run one session for `name` as account `acc` under the project's lock; record it.

    Refused (None) when the project already runs or `max_parallel_runs` runs are going.
    Every WATCH_S seconds (PARALLEL_WATCH_S while other runs go) a watchdog samples usage and stops the run (`stopped`
    in the record) when `stop_reason` gives a reason. `note` is a one-off
    instruction for this run, put before the prompt and kept in the record;
    the answer stored for `name` (`store_note`) goes in first, once the run has the lock.
    """
    with _flock("runs.lock"):  # check and take in one step: two starts cannot both pass
        if why := refusal(cfg, _runs(), name):
            return print(why)
        lockf = open(_run_file(name, ".lock"), "a")
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _run_file(name, ".stop").unlink(missing_ok=True)
        _write(_run_file(name, ".json"), json.dumps({"project": name, "started": now(cfg).isoformat(timespec="seconds")}))
    stored, started = "", []
    try:
        stored = take_note(name)  # an answer written from now on stays for the run after this one
        return _run_locked(cfg, acc, name, manual, sync, "\n\n".join(filter(None, [stored, note])), started)
    except BaseException:
        if stored and not started:  # claude did not start: keep the answer
            store_note(name, stored)
        raise
    finally:
        lockf.close()


def _note_parallel(name, record):
    """Under runs.lock: put the other going projects into `record`, and `name` into their records."""
    others = [r for r in _runs() if r.get("project") != name]
    record["parallel"] = sorted({*record.get("parallel", []), *(str(r.get("project")) for r in others)})
    for r in others:
        if not r.get("legacy"):  # an older perchd writes its record from memory
            _write(_run_file(r["project"], ".json"),
                   json.dumps({**r, "parallel": sorted({*r.get("parallel", []), name})}))
    return record


def _run_locked(cfg, acc, name, manual, sync, note, started):
    """The part of `run_project` after the lock and the stored answer are taken; `started` gets an item once claude runs."""
    p, num, email = cfg["projects"][name], acc["number"], acc["email"]  # the cswap number only for `cswap run`
    stop, record = _run_file(name, ".stop"), _run_file(name, ".json")
    start = now(cfg)
    sid = str(uuid.uuid4())  # known up front, so the hub can show the run's conversation while it works
    with _flock("runs.lock"):
        _write(record, json.dumps(_note_parallel(name, {
            **_read_record(record, name), "account": email, "started": start.isoformat(timespec="seconds"),
            "host": cfg.get("host_name"), "pid": os.getpid(), "session_id": sid, "manual": manual, "sync": sync,
            "note": note})))
    ensure_path(cfg, full=True)
    env = dict(os.environ)
    if cfg["claude_cmd"] != "claude":  # cswap execs `claude` from PATH: shim it
        shim = state("shim")
        shim.mkdir(exist_ok=True)
        link = shim / f".claude.{os.getpid()}"
        link.unlink(missing_ok=True)
        link.symlink_to(Path(shutil.which(cfg["claude_cmd"]) or cfg["claude_cmd"]).resolve())
        os.replace(link, shim / "claude")  # another run uses the shim too: never without it
        env["PATH"] = f"{shim}:{env['PATH']}"
    prompt = ((p.get("prompt") or cfg.get("prompt") or DEFAULT_PROMPT).replace("{roadmap}", p["roadmap"])
              + "\n\n" + SHARED_RULE + "\n\n" + DONE_RULE)
    if note:
        prompt = f"Instruction for this run from the user: {note}\n\n{prompt}"
    limit = ["timeout", f"{cfg['max_minutes']}m"] if float(cfg["max_minutes"] or 0) > 0 else []
    cmd = ["nice", "-n", "10", *limit, cfg["cswap_cmd"], "run",
           num, "--", "-p", prompt, "--session-id", sid, "--output-format", "json", *p["claude_args"]]
    log = state("logs", name, start.strftime("%Y%m%dT%H%M%S") + ".json")
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "w") as out, open(log.with_suffix(".err"), "w") as err:
        proc = subprocess.Popen(cmd, cwd=p["path"], env=env, stdout=out, stderr=err, start_new_session=True)
        started.append(proc)
        stopped, checked = None, time.monotonic()
        while True:  # every few seconds a stop request (stop-run), every WATCH_S or PARALLEL_WATCH_S the usage
            try:
                code = proc.wait(timeout=5)
                break
            except subprocess.TimeoutExpired:
                waited = time.monotonic() - checked
                if stop.exists():
                    stopped = "stopped by hand"
                elif waited >= WATCH_S or waited >= PARALLEL_WATCH_S and len(runs_now()) > 1:
                    checked = time.monotonic()
                    stopped = stop_reason(cfg, email, acc, sample(cfg, force=True).get(email), manual)
                if stopped:
                    code = _kill(proc)
                    break
    after = sample(cfg, force=True).get(email, {})
    res = _parse_result(log.read_text())
    take_done(p)
    rec = {"project": name, "account": email, "account_number": num, "start": start.isoformat(timespec="seconds"),
           "end": now(cfg).isoformat(timespec="seconds"), "exit": code,
           "d7_before": acc["d7"], "d7_after": after.get("d7"), "h5_before": acc["h5"],
           "h5_after": after.get("h5"), "summary": str(res.get("result", ""))[:300],
           "cost": res.get("total_cost_usd", res.get("cost_usd")), "log": str(log),
           "session_id": res.get("session_id") or sid, "stopped": stopped,
           "manual": manual, "blocked": blocked(p), "sync": sync, "note": note}
    with _flock("runs.lock"):
        rec["parallel"] = _note_parallel(name, _read_record(record, name))["parallel"]
        append(state("runs.jsonl"), rec)
        stop.unlink(missing_ok=True)
        record.unlink(missing_ok=True)
    return rec


def start_detached(name, sync=""):
    """Run `tick --project NAME --scheduled` in its own transient user unit; False when that fails.

    The timer's service is oneshot: it would block the next tick until the run ends,
    and systemd kills whatever a service leaves behind.
    """
    exe = shutil.which("systemd-run")
    if not exe:
        return False
    unit = f"perchd-run-{re.sub(r'[^A-Za-z0-9_.-]', '_', name)}-{datetime.now():%Y%m%d%H%M%S}"
    env = [f"--setenv={k}={os.environ[k]}" for k in ("PERCHD_HOME", "AUTORUN_HOME") if os.environ.get(k)]
    cmd = [exe, "--user", "--collect", "--unit", unit, *env, sys.executable, "-m", "perchd", "tick",
           "--project", name, "--scheduled", *(["--sync", sync] if sync else [])]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"systemd-run failed: {e}")
        return False
    if r.returncode:
        print(f"systemd-run failed: {r.stderr.strip()}")
        return False
    print(f"started {name} in unit {unit}")
    return True


def tick(dry_run=False, only=None, ignore_window=False, note="", scheduled=False, sync="", detach=False):
    """Sample usage, decide, and (unless dry_run) run one session; `note` goes to that run only.

    Parameters
    ----------
    scheduled : bool
        `only` was picked by a timer tick: it must still be ready.
    sync : str
        The sync note of that tick, kept when this one has nothing to add.
    detach : bool
        The timer's tick: with `max_parallel_runs` above 1 the run gets its own unit.
    """
    cfg = load_config()
    accs = sample(cfg, force=True)
    if migrate(cfg, accs):
        save_config(cfg)
    skip = set()
    while True:  # a project that needs a sync is marked and skipped; try the next one
        acc, proj, why = decide(cfg, accs, now(cfg), only, ignore_window, skip, scheduled)
        print(("[dry-run] " if dry_run else "") + why)
        if not proj or dry_run:
            return
        ok, sync_note = sync_repo(cfg["projects"][proj]["path"])
        if ok:
            mark_sync(proj)
            break
        mark_sync(proj, sync_note)
        print(f"{proj}: {sync_note}")
        skip.add(proj)
    sync_note = sync_note or sync
    if detach and max_runs(cfg) > 1 and start_detached(proj, sync_note):
        return
    rec = run_project(cfg, acc, proj, manual=ignore_window, sync=sync_note, note=note)
    print(json.dumps(rec, indent=1) if rec else "")


def status(host=None):
    """Everything the TUI needs, in one dict.

    `host` is the name the caller knows this machine by (the hub passes its
    hosts.toml / ssh name); else config `host_name`, else "local". The system
    hostname is never used: two machines can print the same one.
    """
    cfg = load_config()
    t = now(cfg)
    accs = sample(cfg)
    if migrate(cfg, accs):
        save_config(cfg)
    samples, day = today_samples(t), t.date().isoformat()
    going = [{**r, "limits": run_limits(cfg, r, accs.get(r.get("account")), t),
              **run_progress(cfg["projects"][r["project"]]["path"], r.get("started") or "")}
             if r.get("project") in cfg["projects"] else r for r in runs_now()]
    busy = {r.get("project") for r in going}
    projects, sync = [], needs_sync()
    for n, p in cfg["projects"].items():
        rt = runs(n, day)
        last = (runs(n) or [None])[-1]
        st = project_state(p)
        if n in busy:
            st = "running"
        elif st == "ready" and n in sync:
            st = "needs sync"
        done, total = progress(p)
        projects.append({"name": n, "path": p["path"], "roadmap": p["roadmap"],
                         "account": by_email(p["account"]), "priority": p["priority"], "enabled": p["enabled"], "paused": p["paused"],
                         "archived": p.get("archived", False), "marked": p.get("marked", True),
                         "state": st, "blocked": blocked(p), "done": done, "total": total,
                         "runs_today": len(rt), "last_run": last,
                         "claude_args": p.get("claude_args"), "agy_args": p.get("agy_args"),
                         "sync": sync[n]["reason"] if n in sync else ""})
    _, proj, why = decide(cfg, accs, t, exclude=sync)
    timer = Path.home() / ".config/systemd/user/timers.target.wants/perchd.timer"
    from perchd import harness
    return {"host": host or cfg.get("host_name") or "local", "now": t.isoformat(timespec="seconds"), "timer": timer.exists(),
            "config": {k: v for k, v in cfg.items() if k != "projects" and k not in OLD_KEYS},
            "window": {"inside": window(cfg, t)[0], "opens_in_min": window(cfg, t)[1]},
            "accounts": account_info(cfg, accs, samples, t.date(), t), "projects": projects,
            "budget": budget(cfg, accs, t.date()),
            "running": going[0] if going else None, "runs": going, "decision": {"project": proj, "reason": why}, "harnesses": harness.info(cfg),
            "samples": [{"ts": s["ts"], **{n: a["d7"] for n, a in s["acc"].items()}} for s in samples]}


def current_step(sid, lines=3):
    """First `lines` lines of the last assistant text of session `sid` (its transcript), or ''."""
    from perchd import sessions

    try:
        for f in sessions.find_transcript(sid):
            for role, text in reversed(sessions.preview(f, n=6)):
                if role == "assistant":
                    return "\n".join(text.splitlines()[:lines])
    except (OSError, ValueError):
        pass
    return ""


def _records(path, size):
    """(message records in the last `size` bytes of a transcript, whether that was the whole file)."""
    with open(path, "rb") as f:
        start = max(0, f.seek(0, os.SEEK_END) - size)
        f.seek(start)
        lines = f.read().split(b"\n")
    out = []
    for raw in lines[1 if start else 0:]:  # a tail starts inside a line
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("type") in ("user", "assistant") and isinstance(d.get("message"), dict):
            out.append(d)
    return out, not start


def _last_tool(records):
    """{"tool", "detail", "at"} of the newest tool_use in `records`, or {}."""
    for d in reversed(records):
        content = d["message"].get("content")
        if d["type"] != "assistant" or not isinstance(content, list):
            continue
        for c in reversed(content):
            if isinstance(c, dict) and c.get("type") == "tool_use":
                args = c.get("input") if isinstance(c.get("input"), dict) else {}
                keys = ("command", "file_path", "notebook_path", "description", "pattern", "query", "url", "skill")
                detail = next((str(args[k]) for k in keys if args.get(k)), "")
                if d.get("cwd"):
                    detail = detail.removeprefix(f"{d['cwd']}/")
                detail = "".join(ch for ch in " ".join(detail.split()) if ch.isprintable())
                detail = re.sub(r"^cd \S+\s*(;|&&)?\s*", "", detail) or detail  # the run's own folder adds nothing
                return {"tool": str(c.get("name") or ""), "detail": detail[:200], "at": _stamp(d)}
    return {}


def _stamp(record):
    """A record's ISO timestamp, or '' when missing or garbled."""
    try:
        datetime.fromisoformat(record["timestamp"])
    except (KeyError, TypeError, ValueError):
        return ""
    return record["timestamp"]


def _tail_tool(path):
    """(records, last tool) from the end of a transcript; reads more only when the tail has no tool call."""
    for size in (64 << 10, 1 << 20):  # one record (a written file, a pasted image) can exceed the first tail
        records, whole = _records(path, size)
        tool = _last_tool(records)
        if tool or whole:
            break
    return records, tool


def run_activity(sid):
    """What session `sid` and its subagents did last, from their transcripts.

    Returns
    -------
    dict
        ``{"agents": [{"desc", "model", "state", "tool", "detail", "at"}], "main": {"tool", "detail", "at"}}``,
        agents newest first, state "running" or "done"; empty where nothing can be read.
    """
    from perchd import sessions

    out = {"agents": [], "main": {}}
    try:
        files = sessions.find_transcript(sid)
    except (OSError, ValueError):
        return out
    for f in files[:1]:
        try:
            out["main"] = _tail_tool(f)[1]
        except OSError:
            pass
        for a in (f.parent / sid / "subagents").glob("agent-*.jsonl"):
            try:
                meta = json.loads(a.with_suffix(".meta.json").read_text())
                records, tool = _tail_tool(a)
                if not records or not isinstance(meta, dict):
                    continue
            except (OSError, ValueError):
                continue
            last = records[-1]
            done = last["type"] == "assistant" and last["message"].get("stop_reason") == "end_turn"
            out["agents"].append({"desc": str(meta.get("description") or meta.get("agentType") or ""),
                                  "model": str(meta.get("model") or last["message"].get("model") or ""),
                                  "state": "done" if done else "running", "tool": tool.get("tool", ""),
                                  "detail": tool.get("detail", ""), "at": _stamp(last)})
    out["agents"].sort(key=lambda a: a["at"], reverse=True)
    return out


def show(name):
    """Everything this machine knows about project `name`, as one dict (raises KeyError when unknown)."""
    cfg = load_config()
    p = cfg["projects"][name]
    t = now(cfg)
    run = next((r for r in runs_now() if r.get("project") == name), None)
    done, total = progress(p)
    st, sync = project_state(p), needs_sync()
    cur = None
    if run:
        st = "running"
        accs = sample(cfg)
        cur = {**run, "limits": run_limits(cfg, run, accs.get(run.get("account")), t),
               **run_progress(p["path"], run.get("started") or ""),
               "step": current_step(run["session_id"]) if run.get("session_id") else "",
               "activity": run_activity(run["session_id"]) if run.get("session_id") else {}}
    elif st == "ready" and name in sync:
        st = "needs sync"
    last = (runs(name) or [None])[-1]
    if last:
        text = Path(last["log"]).read_text() if Path(last["log"]).exists() else ""
        last = {**last, "end_reason": end_reason(last), "result": _parse_result(text).get("result", "")}
    prompt = p.get("prompt") or cfg.get("prompt")
    return {"name": name, "state": st,
            "config": {"path": p["path"], "roadmap": p["roadmap"], "account": by_email(p["account"]),
                       "priority": p["priority"], "enabled": p["enabled"], "paused": p["paused"],
                       "marked": p.get("marked", True), "archived": p.get("archived", False),
                       "prompt": "custom" if prompt else "default"},
            "progress": {"done": done, "total": total},
            "blocked": blocked(p), "finished": finished(p), "pending_note": pending_note(name), "needs_sync": sync[name]["reason"] if name in sync else None,
            "running": cur, "last_run": last, "runs_today": len(runs(name, t.date().isoformat()))}
