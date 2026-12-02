"""Past Claude Code sessions of a project, read from the transcript files.

Claude Code stores one transcript per session in
``<config dir>/projects/<encoded cwd>/<session id>.jsonl``. The config dir is
``~/.claude``, or a cswap session profile
``~/.local/share/claude-swap/sessions/<n>-<email>/`` for ``cswap run`` without
``--share-history``. Both places are scanned.

Tokens are counted as ``input + output + cache_creation`` per API message
(cache reads are kept separately as ``cache_read``, because they are cheap
and would dominate the sum). Claude Code writes one line per content block,
so consecutive lines with the same ``message.id`` are counted once.

The parse result per file is cached by (size, mtime) in the state dir; a file
that only grew is parsed from the previous end, so live transcripts stay cheap.
"""

import json
import re
from datetime import datetime
from pathlib import Path

from autorun import core

CSWAP_DIR = Path.home() / ".local/share/claude-swap"
_cache = None


def encode(path):
    """Claude Code's directory name for a cwd: every non-alphanumeric char becomes '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def transcript_dirs(path):
    """Return [(dir, account or None)] that can hold transcripts of `path`."""
    enc = encode(Path(path).expanduser())
    out = [(Path.home() / ".claude/projects" / enc, None)]
    for prof in sorted((CSWAP_DIR / "sessions").glob("*")):
        d = prof / "projects" / enc
        if not (prof / "projects").is_symlink():  # a shared-history profile links to ~/.claude
            out.append((d, prof.name.split("-", 1)[0]))
    return [(d, a) for d, a in out if d.is_dir()]


def account_map():
    """cswap account uuid -> account number, from cswap's sequence.json."""
    try:
        seq = json.loads((CSWAP_DIR / "sequence.json").read_text())
        return {a.get("uuid"): n for n, a in seq.get("accounts", {}).items()}
    except (OSError, ValueError):
        return {}


def _load_cache():
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(core.state("sessions_cache.json").read_text())
        except (OSError, ValueError):
            _cache = {}
    return _cache


def _save_cache():
    if _cache is not None:
        p = core.state("sessions_cache.json")
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(_cache))
        tmp.replace(p)


def _text(content):
    """Plain text of a message content (string or list of blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _is_prompt(d):
    """True for a line the user typed (not a tool result, command echo or meta line)."""
    if d.get("type") != "user" or d.get("isMeta") or d.get("isSidechain"):
        return False
    t = _text(d.get("message", {}).get("content")).strip()
    return bool(t) and not t.startswith(("<command", "<local-command", "<system", "Caveat:"))


def parse(file):
    """Return the cached summary of one transcript, parsing only what is new."""
    cache = _load_cache()
    st = file.stat()
    key = str(file)
    c = cache.get(key)
    if c and c["size"] == st.st_size and c["mtime"] == st.st_mtime:
        return c
    if not c or st.st_size < c["size"]:  # new or rewritten: start over
        c = {"offset": 0, "tokens": 0, "cache_read": 0, "by_day": {}, "prompt": None, "title": None,
             "account_uuid": None, "last_id": None, "messages": 0, "last_ts": None}
    with open(file, "rb") as f:
        f.seek(c["offset"])
        for raw in f:
            if not raw.endswith(b"\n"):
                break  # a line still being written; read it next time
            c["offset"] += len(raw)
            if not (b'"type":"assistant"' in raw or b'"type":"ai-title"' in raw
                    or (c["prompt"] is None and b'"type":"user"' in raw)
                    or b'"type":"session-owner"' in raw):
                continue
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            t = d.get("type")
            if t == "assistant":
                m = d.get("message") or {}
                if m.get("id") == c["last_id"]:
                    continue
                c["last_id"] = m.get("id")
                u = m.get("usage") or {}
                n = (u.get("input_tokens") or 0) + (u.get("output_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
                day = _local_day(d.get("timestamp"))
                c["tokens"] += n
                c["cache_read"] += u.get("cache_read_input_tokens") or 0
                c["by_day"][day] = c["by_day"].get(day, 0) + n
                c["messages"] += 1
                c["last_ts"] = d.get("timestamp") or c["last_ts"]
            elif t == "user" and c["prompt"] is None and _is_prompt(d):
                c["prompt"] = _text(d["message"]["content"]).strip().splitlines()[0][:200]
            elif t == "session-owner":
                c["account_uuid"] = d.get("accountUuid") or c["account_uuid"]  # the latest owner wins
            elif t == "ai-title":
                c["title"] = d.get("aiTitle") or c["title"]
    c["size"], c["mtime"] = st.st_size, st.st_mtime
    cache[key] = c
    return c


def _local_day(ts):
    """Date of a transcript time in the configured zone (core.zone), not the machine's."""
    return core.day_of(ts) if ts else core.now().date().isoformat()


def _iso(epoch):
    return datetime.fromtimestamp(epoch, core.zone()).isoformat(timespec="seconds")


def files(path):
    """Return [(file, account from location)] of all transcripts of `path`, newest first."""
    out = [(f, acc) for d, acc in transcript_dirs(path) for f in d.glob("*.jsonl")]
    return sorted(out, key=lambda x: x[0].stat().st_mtime, reverse=True)


def list_sessions(path, limit=10):
    """The `limit` most recent sessions of a project with prompt, tokens and account."""
    accs, today, out = account_map(), core.now().date().isoformat(), []
    for f, loc_acc in files(path)[:limit]:
        c = parse(f)
        out.append({"id": f.stem, "file": str(f), "prompt": c["prompt"] or "(no prompt)", "title": c["title"],
                    "last_activity": _iso(f.stat().st_mtime),
                    "tokens": c["tokens"], "cache_read": c["cache_read"], "tokens_today": c["by_day"].get(today, 0),
                    "messages": c["messages"], "account": loc_acc or accs.get(c["account_uuid"]),
                    "profile_account": loc_acc})
    _save_cache()
    return out


def summary(projects):
    """Per project: tokens today, last activity and number of sessions (parses only today's files)."""
    t = core.now()
    today = t.date().isoformat()
    day0 = t.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    out = {}
    for name, p in projects.items():
        fs = files(p["path"])
        tok = sum(parse(f)["by_day"].get(today, 0) for f, _ in fs if f.stat().st_mtime >= day0)
        last = fs[0][0].stat().st_mtime if fs else None
        out[name] = {"tokens_today": tok, "sessions": len(fs),
                     "last_activity": _iso(last) if last else None}
    _save_cache()
    return out


def preview(file, n=8, tail_bytes=400_000):
    """The last `n` user/assistant text messages of a transcript, oldest first."""
    p = Path(file)
    with open(p, "rb") as f:
        f.seek(max(0, p.stat().st_size - tail_bytes))
        lines = f.read().split(b"\n")[1:]
    msgs, last_id = [], None
    for raw in lines:
        if b'"type":"user"' not in raw and b'"type":"assistant"' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if d.get("type") == "user" and _is_prompt(d):
            msgs.append(("user", _text(d["message"]["content"]).strip()))
        elif d.get("type") == "assistant":
            t = _text((d.get("message") or {}).get("content")).strip()
            if t:
                mid = d["message"].get("id")
                if mid == last_id and msgs and msgs[-1][0] == "assistant":
                    msgs[-1] = ("assistant", msgs[-1][1] + "\n" + t)
                else:
                    msgs.append(("assistant", t))
                last_id = mid
    return msgs[-n:]


# ---------------------------------------------------------------- folders
def git_root(path):
    """The nearest folder at or above `path` that holds `.git`, else `path` itself."""
    p = Path(path).expanduser()
    for d in (p, *p.parents):
        if (d / ".git").exists():
            return str(d)
    return str(p)


def projects_dirs():
    """[(projects dir, cswap account or None)]: ~/.claude/projects and the cswap profiles with own history."""
    out = [(Path.home() / ".claude/projects", None)]
    for prof in sorted((CSWAP_DIR / "sessions").glob("*")):
        if (prof / "projects").is_dir() and not (prof / "projects").is_symlink():
            out.append((prof / "projects", prof.name.split("-", 1)[0]))
    return [(d, a) for d, a in out if d.is_dir()]


def head(file, lines=60):
    """(cwd, entrypoint) of the first message line of a transcript; entrypoint "cli" is an interactive session."""
    try:
        with open(file, "rb") as f:
            for i, raw in enumerate(f):
                if i >= lines:
                    break
                if b'"cwd"' in raw:
                    try:
                        d = json.loads(raw)
                    except ValueError:
                        continue
                    return d.get("cwd"), d.get("entrypoint")
    except OSError:
        pass
    return None, None


def head_cwd(file):
    return head(file)[0]


def recent(days=14):
    """Project folders with a transcript written in the last `days` days: [{path, last_activity, sessions}].

    The folder is the git root of the session's cwd (read from the newest
    transcript, since the encoded directory name cannot be decoded safely).
    Only interactive sessions count (entrypoint "cli"): `claude -p` runs, such
    as research helpers, and folders under /tmp are left out.
    """
    since = datetime.now().timestamp() - days * 86400
    out = {}
    for base, _ in projects_dirs():
        for d in base.iterdir():
            if not d.is_dir():
                continue
            fs = [(f.stat().st_mtime, f) for f in d.glob("*.jsonl")]
            fresh = [x for x in fs if x[0] >= since]
            if not fresh:
                continue
            cwd = mtime = None
            for m, f in sorted(fresh, reverse=True)[:5]:
                c, entry = head(f)
                if c and entry == "cli":
                    cwd, mtime = c, m
                    break
            if not cwd or cwd.startswith("/tmp/"):
                continue
            root = git_root(cwd) if Path(cwd).is_dir() else cwd
            r = out.setdefault(root, {"path": root, "last_activity": 0, "sessions": 0})
            r["last_activity"] = max(r["last_activity"], mtime)
            r["sessions"] += len(fresh)
    for r in out.values():
        r["last_activity"] = _iso(r["last_activity"])
    return sorted(out.values(), key=lambda r: r["last_activity"], reverse=True)


# ---------------------------------------------------------------- moving a session
def find_transcript(sid):
    """Every `<sid>.jsonl` under the projects dirs (Claude Code's --resume refuses an id found twice)."""
    return [f for base, _ in projects_dirs() for f in base.glob(f"*/{sid}.jsonl")]


def _rewrite(src, dst, old, new):
    """Copy a transcript, changing every `cwd` at or below `old` to the same place below `new`.

    Lines are re-serialised only when they change (Claude Code writes compact
    JSON, so unchanged lines stay byte-identical). Returns the number of
    rewritten lines.
    """
    n = 0
    tmp = dst.with_name(dst.name + ".tmp")
    with open(src, encoding="utf-8") as fi, open(tmp, "w", encoding="utf-8") as fo:
        for line in fi:
            if '"cwd"' in line:
                try:
                    d = json.loads(line)
                except ValueError:
                    d = None
                c = d.get("cwd") if isinstance(d, dict) else None
                if isinstance(c, str) and (c == old or c.startswith(old.rstrip("/") + "/")):
                    d["cwd"] = new + c[len(old):]
                    line = json.dumps(d, ensure_ascii=False, separators=(",", ":")) + "\n"
                    n += 1
            fo.write(line)
    tmp.replace(dst)
    return n


def move(sid, target, source=None):
    """Move session `sid` to project folder `target`, in the same projects dir (~/.claude or a cswap profile).

    Moves `<sid>.jsonl` and its `<sid>/` sidecar folder (subagents, tool
    results) to the directory Claude Code uses for `target`, rewriting the
    `cwd` fields from `source` (default: the git root of the session's first
    cwd) to `target`. The originals are copied to state/moved-backups/ first.
    Claude Code keeps no session index: `--resume ID` looks in the cwd's
    project directory and then scans all project directories for the file.
    """
    import shutil
    target = str(Path(target).expanduser())
    found = find_transcript(sid)
    if len(found) != 1:
        raise ValueError(f"session {sid}: {'not found' if not found else f'found {len(found)} times'}")
    src = found[0]
    old = source or git_root(head_cwd(src) or "")
    if not old:
        raise ValueError(f"session {sid}: no cwd in the transcript; give the source folder")
    dst_dir = src.parent.parent / encode(target)
    dst = dst_dir / src.name
    if dst_dir == src.parent:
        raise ValueError(f"session {sid} is already in {target}")
    side = src.with_suffix("")
    if dst.exists() or dst.with_suffix("").exists():
        raise ValueError(f"{dst} already exists")
    bdir = core.state("moved-backups")
    bdir.mkdir(parents=True, exist_ok=True)
    backup = bdir / f"{sid}.jsonl.orig"
    shutil.copy2(src, backup)
    if side.is_dir():
        shutil.copytree(side, bdir / f"{sid}.orig", dirs_exist_ok=True)
    dst_dir.mkdir(parents=True, exist_ok=True)
    n = _rewrite(src, dst, old, target)
    shutil.copystat(src, dst)
    if side.is_dir():
        shutil.move(str(side), str(dst.with_suffix("")))
        for f in dst.with_suffix("").rglob("*.jsonl"):
            n += _rewrite(f, f, old, target)
    src.unlink()
    acc = next((a for base, a in projects_dirs() if src.parent.parent == base), None)
    return {"id": sid, "profile_account": acc, "from": str(src), "to": str(dst), "old_root": old, "new_root": target,
            "rewritten": n, "backup": str(backup)}
