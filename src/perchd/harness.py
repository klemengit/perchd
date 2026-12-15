"""Coding agents ("harnesses") whose sessions the hub lists: Claude Code and Google Antigravity (agy).

Each harness reads its own session store on this machine and returns rows in
the shape `sessions.py` uses for Claude Code, so the hub treats them alike:

- `recent(days)`: project folders with a session in the last `days` days,
  [{path, last_activity, sessions}], the folder being the git root of the
  session's cwd;
- `list_sessions(path, limit)`: the newest sessions of a folder, newest first,
  with every field the hub reads (`tokens`, `prompt`, `file`, ...; safe
  defaults where the harness has no such data);
- `live_ids()`: {pid: session id} of the harness's running processes;
- `argv(conf, flags, sid)`: the command that starts (or resumes) a session.

`caps` says what else works: "transcript" (conversation preview), "move",
"inbox", "autorun", "tokens". Only Claude Code has them; the hub falls back
to the title, the prompts or the terminal screen for the others.

To add a harness: subclass Harness, fill its fields and methods, add it to
HARNESSES, and give it `<name>_cmd`, `<name>_enabled` and `<name>_args` in
core.DEFAULTS and core.PROJECT_DEFAULTS. Never write to a harness's files.
"""

import json
import os
import re
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

from perchd import core, sessions


def warn(msg):
    """A warning on stderr (stdout of --json commands stays clean)."""
    print(f"perchd: {msg}", file=sys.stderr)


def _ts(iso):
    """Epoch seconds of an ISO time (0 for None)."""
    return datetime.fromisoformat(iso).timestamp() if iso else 0.0


def proc_start(pid):
    """Start time of process `pid` in clock ticks (/proc/PID/stat field 22), or None when it is gone."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    return stat.rsplit(")", 1)[1].split()[19]  # fields after the command name start at field 3


def parents(pid, depth=3):
    """Up to `depth` ancestor pids of `pid` (its parent first), without pid 1."""
    out = []
    for _ in range(depth):
        try:
            pid = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1]
        except (OSError, IndexError):
            break
        if pid in ("0", "1"):
            break
        out.append(pid)
    return out


def own_pids(names):
    """Pids of this user's processes whose command name is one of `names`."""
    uid, out = os.getuid(), []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            if d.stat().st_uid == uid and (d / "comm").read_text().strip() in names:
                out.append(d.name)
        except OSError:
            continue
    return out


class Harness:
    """A coding agent. Fields describe it; methods read its sessions on this machine."""

    name = ""            # "harness" in JSON rows, and the config key prefix
    label = ""           # shown in the hub's picker
    apps = ()            # hc status.app values of its terminals
    argv0 = ()           # foreground program names, used when hc reports no app
    caps = frozenset()   # "transcript", "move", "inbox", "autorun", "tokens"
    resume_flag = "--resume"

    @property
    def cmd_key(self):
        return f"{self.name}_cmd"

    @property
    def args_key(self):
        return f"{self.name}_args"

    def enabled(self, cfg):
        """On when `<name>_enabled` (default true) and its state is on this machine."""
        return bool(cfg.get(f"{self.name}_enabled", True)) and self.installed()

    def installed(self):
        return True

    def recent(self, days):
        return []

    def list_sessions(self, path, limit=10):
        return []

    def live_ids(self):
        return {}

    def argv(self, conf, flags, sid=None):
        """argv that starts a session (or resumes `sid`) with the host's command and the project's flags."""
        return [conf.get(self.cmd_key) or self.name, *flags, *([self.resume_flag, sid] if sid else [])]

    def argv_session(self, argv):
        """Session id given on a command line (`--resume ID`), or None. May be stale: the last resort."""
        argv = list(argv or [])
        for i, a in enumerate(argv):
            if a in (self.resume_flag, *self.resume_aliases) and i + 1 < len(argv):
                return argv[i + 1]
            for f in (self.resume_flag, *self.resume_aliases):
                if f.startswith("--") and a.startswith(f + "="):
                    return a.split("=", 1)[1]
        return None

    resume_aliases = ()


class Claude(Harness):
    """Claude Code: transcripts in ~/.claude/projects (sessions.py), running sessions in ~/.claude/sessions."""

    name, label = "claude", "Claude Code"
    apps, argv0 = ("claude-code",), ("claude",)
    caps = frozenset({"transcript", "move", "inbox", "autorun", "tokens"})
    resume_aliases = ("-r",)

    def enabled(self, cfg):
        return True

    def recent(self, days):
        return sessions.recent(days)

    def list_sessions(self, path, limit=10):
        return sessions.list_sessions(path, limit)

    def live_ids(self):
        """{pid: session id} from the `<pid>.json` file Claude Code keeps for each running process.

        The file names the session the process works on now (also after /clear or /resume, where
        `--resume` on the command line is stale). A file whose `procStart` differs from the
        process's start time is left from an older process with the same pid.
        """
        dirs = [Path.home() / ".claude/sessions", *sorted((sessions.CSWAP_DIR / "sessions").glob("*/sessions"))]
        out = {}
        for d in dirs:
            for f in d.glob("*.json") if d.is_dir() else ():
                try:
                    j = json.loads(f.read_text())
                except (OSError, ValueError):
                    continue
                pid, sid = str(j.get("pid") or f.stem), j.get("sessionId")
                start = proc_start(pid)
                if sid and start is not None and str(j.get("procStart") or start) == start:
                    out[pid] = sid
        return out


class Agy(Harness):
    """Google Antigravity CLI (`agy`), state in ~/.gemini/antigravity-cli.

    conversation_summaries.db lists every conversation, also `agy -p` runs and
    sub-agents. An interactive session is one the user typed into, so it is
    in history.jsonl. A new conversation's first prompt is written there
    without its id; it belongs to the next new id in the same workspace. A
    running agy process holds `presence/<id>.lock` of its conversation open.
    """

    name, label = "agy", "Antigravity"
    apps, argv0 = ("antigravity",), ("agy", "antigravity")
    caps = frozenset()
    resume_aliases = ("--conversation", "-r")

    @staticmethod
    def state_dir():
        return Path.home() / ".gemini/antigravity-cli"

    def installed(self):
        return (self.state_dir() / "conversation_summaries.db").is_file()

    # ------------------------------------------------------------ reading
    def history(self):
        """{conversation id: {"prompts": [text...], "workspace": path}} of the conversations typed into,
        and the prompts that could not be tied to one: [(workspace, text)]."""
        convs, pending, loose = {}, {}, []
        try:
            lines = (self.state_dir() / "history.jsonl").read_text(errors="replace").splitlines()
        except OSError:
            return convs, loose
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            text = (e.get("display") or "").strip()
            ws, cid = e.get("workspace") or "", e.get("conversationId")
            typed = bool(text) and not text.startswith("/") and e.get("type") != "slash_command"
            if not cid:
                if typed:
                    if ws in pending:
                        loose.append((ws, pending[ws]))
                    pending[ws] = text
                continue
            c = convs.get(cid)
            if c is None:
                c = convs[cid] = {"prompts": [], "workspace": ws}
                if ws in pending:
                    c["prompts"].append(pending.pop(ws))
            if typed:
                c["prompts"].append(text)
        loose += list(pending.items())
        return convs, loose

    def summaries(self):
        """Rows of conversation_summaries.db (opened read-only); [] when it cannot be read."""
        p = self.state_dir() / "conversation_summaries.db"
        if not p.is_file():
            return []
        try:
            con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=2)
            try:
                con.row_factory = sqlite3.Row
                return [dict(r) for r in con.execute(
                    "SELECT conversation_id, title, preview, workspace_uris, last_modified_time,"
                    " nesting_depth, parent_conversation_id FROM conversation_summaries")]
            finally:
                con.close()
        except sqlite3.Error as e:
            warn(f"agy: cannot read {p.name} ({e}); agy sessions left out")
            return []

    def all_sessions(self):
        """Every interactive top-level agy conversation of this machine, newest first."""
        convs, loose = self.history()
        rows = self.summaries()
        loose_by = {(ws, t.splitlines()[0].strip().lower()) for ws, t in loose}
        out = []
        for r in rows:
            cid = r.get("conversation_id")
            if not cid or r.get("nesting_depth") or r.get("parent_conversation_id"):
                continue
            if not (self.state_dir() / "conversations" / f"{cid}.db").is_file():
                continue
            cwd = workspace(r.get("workspace_uris"))
            h = convs.get(cid)
            if h is None:  # a session of one prompt: its prompt has no id; match it by workspace and text
                pre = (r.get("preview") or "").splitlines()[0].strip().lower() if r.get("preview") else ""
                if not pre or (cwd, pre) not in loose_by:
                    continue
                h = {"prompts": [r["preview"].strip()], "workspace": cwd}
            cwd = cwd or h["workspace"]
            if not cwd:
                continue
            last = agy_time(r.get("last_modified_time"))
            if last is None:
                try:
                    last = (self.state_dir() / "conversations" / f"{cid}.db").stat().st_mtime
                except OSError:
                    continue
            prompts = h["prompts"]
            out.append({"id": cid, "harness": self.name, "file": None, "cwd": cwd,
                        "prompt": prompts[0].splitlines()[0].strip()[:200] if prompts else "(no prompt)",
                        "title": r.get("title") or None, "last_activity": sessions._iso(last), "epoch": last,
                        "tokens": 0, "cache_read": 0, "tokens_today": 0, "messages": len(prompts),
                        "account": None, "profile_account": None,
                        "prompts": [p[:500] for p in prompts[-8:]]})
        out.sort(key=lambda s: s["epoch"], reverse=True)
        return out

    @staticmethod
    def _root(cwd):
        return sessions.git_root(cwd) if Path(cwd).is_dir() else cwd

    def recent(self, days):
        since = datetime.now().timestamp() - days * 86400
        out = {}
        for s in self.all_sessions():
            if s["epoch"] < since or s["cwd"].startswith("/tmp/"):
                continue
            root = self._root(s["cwd"])
            r = out.setdefault(root, {"path": root, "last_activity": s["last_activity"], "epoch": s["epoch"], "sessions": 0})
            r["sessions"] += 1  # all_sessions is newest first: the first one set the time
        return [{k: v for k, v in r.items() if k != "epoch"} for r in out.values()]

    def list_sessions(self, path, limit=10):
        """Sessions whose cwd is `path` or has `path` as its git root (as `recent` groups them)."""
        path = str(Path(path).expanduser())
        out = [s for s in self.all_sessions() if s["cwd"] == path or self._root(s["cwd"]) == path]
        return [{k: v for k, v in s.items() if k != "epoch"} for s in out[:limit]]

    def live_ids(self):
        """{pid: conversation id} of running agy processes: the one presence lock each holds open."""
        pres = str(self.state_dir() / "presence") + "/"
        out = {}
        for pid in own_pids(self.argv0):
            ids = set()
            try:
                for fd in Path(f"/proc/{pid}/fd").iterdir():
                    try:
                        t = os.readlink(fd)
                    except OSError:
                        continue
                    if t.startswith(pres) and t.endswith(".lock"):
                        ids.add(t[len(pres):-5])
            except OSError:
                continue
            if len(ids) == 1:
                out[pid] = ids.pop()
        return out


_FRAC = re.compile(r"(\.\d{6})\d+")


def agy_time(s):
    """Epoch seconds of an agy time ('2026-12-15 14:11:13.090563973+00:00', any fraction length), or None.

    None too for agy's placeholder while a conversation runs (`0001-01-01 00:00:00+00:00`) and any
    other time before 1971: the caller then takes the conversation file's mtime.
    """
    if not s:
        return None
    try:
        t = datetime.fromisoformat(_FRAC.sub(r"\1", str(s).strip()))
        return t.timestamp() if t.year >= 1971 else None
    except (ValueError, OverflowError):
        return None


def workspace(uris):
    """The first folder of agy's workspace_uris (a JSON list of percent-encoded file:// URIs), or ''."""
    try:
        lst = json.loads(uris or "[]")
    except ValueError:
        lst = [uris]
    for u in lst if isinstance(lst, list) else []:
        p = urlparse(str(u))
        if p.scheme in ("file", "") and p.path:
            return unquote(p.path).rstrip("/") or "/"
    return ""


HARNESSES = {h.name: h for h in (Claude(), Agy())}
CLAUDE = HARNESSES["claude"]


def get(name):
    """The harness called `name`; Claude Code for None (rows of an older perchd), a bare one for an agent
    perchd does not know (no session store, no capabilities)."""
    if not name:
        return CLAUDE
    if name not in HARNESSES:
        h = Harness()
        h.name, h.label = name, name
        return h
    return HARNESSES[name]


def of_terminal(app, argv0=None):
    """Harness name of an hc terminal from its status app, else its foreground program; None when unknown."""
    for h in HARNESSES.values():
        if app and app in h.apps:
            return h.name
    base = os.path.basename(argv0 or "")
    return next((h.name for h in HARNESSES.values() if base and base in h.argv0), None)


def enabled(cfg=None, only=None):
    """Harnesses on for this machine (Claude Code always); `only` = a name or "all"."""
    cfg = cfg if cfg is not None else core.load_config()
    hs = [h for h in HARNESSES.values() if h.enabled(cfg)]
    return hs if only in (None, "all") else [h for h in hs if h.name == only]


def _guard(h, fn, *args):
    """Claude Code errors surface as before; another harness's error is a warning and no rows."""
    if h is CLAUDE:
        return fn(*args)
    try:
        return fn(*args)
    except Exception as e:  # noqa: BLE001 - a foreign store may change shape at any update
        warn(f"{h.name}: {type(e).__name__}: {e}; its sessions are left out")
        return []


def recent(days, only="all", cfg=None):
    """`sessions.recent` over the harnesses: one row per folder, sessions summed, the newest activity,
    and `harnesses` (names with sessions there)."""
    out = {}
    for h in enabled(cfg, only):
        for r in _guard(h, h.recent, days):
            m = out.get(r["path"])
            if m is None:
                out[r["path"]] = {**r, "harnesses": [h.name]}
                continue
            m["sessions"] += r["sessions"]
            if _ts(r["last_activity"]) > _ts(m["last_activity"]):
                m["last_activity"] = r["last_activity"]
            m["harnesses"].append(h.name)
    return sorted(out.values(), key=lambda r: _ts(r["last_activity"]), reverse=True)


def list_sessions(path, limit=10, only="all", cfg=None):
    """`sessions.list_sessions` over the harnesses, each row with `harness`, newest first."""
    rows = [{**s, "harness": h.name} for h in enabled(cfg, only) for s in _guard(h, h.list_sessions, path, limit)]
    rows.sort(key=lambda s: _ts(s["last_activity"]), reverse=True)
    return rows[:limit]


def live_ids(cfg=None):
    """{pid: {harness, session_id, ppids}} of every running session on this machine that a harness can name.

    `ppids` (up to 3 ancestors) lets the hub match a terminal whose foreground program is a wrapper that
    starts the agent as a child, such as `cswap run`.
    """
    out = {}
    for h in enabled(cfg):
        try:
            ids = h.live_ids()
        except Exception as e:  # noqa: BLE001 - the hub then falls back to what hc reports
            warn(f"{h.name}: live sessions: {type(e).__name__}: {e}")
            continue
        for pid, sid in ids.items():
            out[str(pid)] = {"harness": h.name, "session_id": sid, "ppids": parents(pid)}
    return out


def info(cfg):
    """Per harness for `status --json`: on, its command found here (resolved path), label, caps."""
    out = {}
    for h in HARNESSES.values():
        on = h.enabled(cfg)
        cmd = cfg.get(h.cmd_key) or h.name
        found = shutil.which(cmd) or (shutil.which(cmd, path=str(Path.home() / ".local/bin")) if on else None)
        if on and not found and h is not CLAUDE:
            core.ensure_path(cfg, need=(h.cmd_key,))
            found = shutil.which(cmd)
        out[h.name] = {"enabled": on, "cmd": found or cmd, "found": bool(found), "label": h.label,
                       "caps": sorted(h.caps)}
    return out
