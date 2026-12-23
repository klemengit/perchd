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

from perchd import core

CSWAP_DIR = Path.home() / ".local/share/claude-swap"
_cache = None


def encode(path):
    """Claude Code's directory name for a cwd: every non-alphanumeric char becomes '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def transcript_dirs(path):
    """Return [(dir, account or None)] that can hold transcripts of `path`.

    That is the directory Claude Code names after `path`, plus the directories
    of sessions started in a subfolder (`path/.claude`, `path/src`), which
    `recent()` counts on `path` too: the git root of the cwd read from their
    transcripts is `path`. The encoded name only picks candidates (`path-old`
    also starts with it); the cwd decides.
    """
    p = Path(path).expanduser()
    enc = encode(p)
    out = []
    for base, acc in projects_dirs():
        out.append((base / enc, acc))
        out += [(d, acc) for d in sorted(base.glob(enc + "-*")) if d.is_dir() and _dir_root(d) == str(p)]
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


def _session_cwd(fs):
    """(cwd, mtime) of the newest interactive session among `fs` [(mtime, file)], looking at 5 files."""
    for m, f in sorted(fs, reverse=True)[:5]:
        c, entry = head(f)
        if c and entry == "cli":
            return c, m
    return None, None


def _root(cwd):
    """The project folder of a session cwd: its git root, or the cwd itself when the folder is gone."""
    return git_root(cwd) if Path(cwd).is_dir() else cwd


def _dir_root(d):
    """The project folder of the sessions in a projects subdirectory, as `recent()` counts it."""
    cwd, _ = _session_cwd([(f.stat().st_mtime, f) for f in d.glob("*.jsonl")])
    return _root(cwd) if cwd else None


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
            cwd, mtime = _session_cwd(fresh)
            if not cwd or cwd.startswith("/tmp/"):
                continue
            root = _root(cwd)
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


# ---------------------------------------------------------------- conversation view
_conv_cache: dict = {}
TOOL_WORDS = [  # (tool names, verb, noun): one dim line per turn, "ran 3 commands"
    (("Bash", "BashOutput"), "ran", "command"), (("Edit", "MultiEdit", "NotebookEdit"), "edited", "file"),
    (("Write",), "wrote", "file"), (("Read",), "read", "file"), (("Grep", "Glob"), "searched", "time"),
    (("WebFetch", "WebSearch"), "looked up", "page"), (("Task", "Agent"), "started", "agent"),
]
_SKIP = ("<local-command", "<system", "Caveat:", "<bash-", "<task-notification", "<user-memory", "[Request interrupted")


def _command(t):
    """'/name args' of a `<command-name>` wrapper, else None."""
    m = re.search(r"<command-name>\s*(/?[^<\s]+)\s*</command-name>", t)
    if not m:
        return None
    a = re.search(r"<command-args>(.*?)</command-args>", t, re.S)
    name = m.group(1) if m.group(1).startswith("/") else "/" + m.group(1)
    return (name + " " + (a.group(1).strip() if a else "")).strip()


def _user_text(d):
    """What the user typed in this line ('/cmd args' for a slash command), or None for anything else."""
    if d.get("type") != "user" or d.get("isMeta") or d.get("isSidechain") or d.get("isCompactSummary"):
        return None
    t = _text((d.get("message") or {}).get("content")).strip()
    if not t:
        return None
    if "<command-name>" in t:
        return _command(t)
    if t.startswith(_SKIP) or t.startswith("<command"):
        return None
    return t


def tool_line(counts):
    """'ran 3 commands · edited 2 files' from {tool name: count}."""
    parts, left = [], dict(counts)
    for names, verb, noun in TOOL_WORDS:
        n = sum(left.pop(x, 0) for x in names)
        if n:
            parts.append(f"{verb} {n} {noun}{'s' if n != 1 else ''}")
    for k, v in left.items():
        if k in ("TodoWrite", "ToolSearch"):
            continue
        k = k.split("__", 2)[1] if k.startswith("mcp__") and k.count("__") >= 2 else k  # mcp__todo__update -> todo
        parts.append(f"used {k} {v}×" if v > 1 else f"used {k}")
    return " · ".join(parts)


def conversation(file, turns=30, ai_lines=4, tail_bytes=3_000_000):
    """The last `turns` exchanges of a transcript, compact, oldest first, cached by (file, size, mtime).

    Items: {"k": "user", "t": text} (full text; a slash command as '/name args'),
    {"k": "tools", "t": "ran 3 commands · read 5 files"} (one per turn) and
    {"k": "ai", "t": first `ai_lines` lines of the turn's last reply, "cut": bool}.
    Only the tail of a big file is read.
    """
    p = Path(file)
    st = p.stat()
    key = (str(p), st.st_size, st.st_mtime)
    if key in _conv_cache:
        return _conv_cache[key]
    with open(p, "rb") as f:
        f.seek(max(0, st.st_size - tail_bytes))
        lines = f.read().split(b"\n")
    if st.st_size > tail_bytes:
        lines = lines[1:]
    out, turn = [], None

    def close():
        if turn is None:
            return
        if turn["tools"]:
            out.append({"k": "tools", "t": tool_line(turn["tools"])})
        if turn["reply"]:
            ls = turn["reply"].strip().splitlines()
            out.append({"k": "ai", "t": "\n".join(ls[:ai_lines]), "cut": len(ls) > ai_lines})
    for raw in lines:
        if b'"type":"user"' not in raw and b'"type":"assistant"' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if d.get("type") == "user":
            u = _user_text(d)
            if u is not None:
                close()
                out.append({"k": "user", "t": u})
                turn = {"tools": {}, "reply": ""}
        elif d.get("type") == "assistant" and not d.get("isSidechain"):
            if turn is None:
                turn = {"tools": {}, "reply": ""}
            for b in (d.get("message") or {}).get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use":
                    turn["tools"][b.get("name", "?")] = turn["tools"].get(b.get("name", "?"), 0) + 1
                elif b.get("type") == "text" and b.get("text", "").strip():
                    turn["reply"] = b["text"]  # the last text of the turn is its answer
    close()
    starts = [i for i, x in enumerate(out) if x["k"] == "user"]
    res = out[starts[-turns]:] if len(starts) > turns else out
    _conv_cache.clear() if len(_conv_cache) > 64 else None
    _conv_cache[key] = res
    return res


def transcript(ref, turns=30):
    """Conversation of a session id (found under the projects dirs) or a transcript file path."""
    if "/" in ref:
        f = Path(ref)
    else:
        found = find_transcript(ref)
        if not found:
            raise ValueError(f"session {ref}: not found")
        f = max(found, key=lambda x: x.stat().st_mtime)
    return {"id": f.stem, "file": str(f), "items": conversation(f, turns)}


# ---------------------------------------------------------------- inbox
def repo_root(path):
    """Nearest folder at or above `path` with `.git`, else None."""
    p = Path(path)
    for d in (p, *p.parents):
        if (d / ".git").exists():
            return str(d)
    return None


_CD = re.compile(r"(?:^|&&|;|\|\||\n)\s*cd\s+(\"[^\"]+\"|'[^']+'|[^\s;&|]+)")


def work_paths(file, tail_bytes=3_000_000):
    """Paths a session worked on: file arguments of Read/Edit/Write/NotebookEdit and `cd` targets in Bash."""
    p = Path(file)
    st = p.stat()
    with open(p, "rb") as f:
        f.seek(max(0, st.st_size - tail_bytes))
        data = f.read()
    out = []
    for raw in data.split(b"\n"):
        if b'"tool_use"' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        cwd = d.get("cwd") or ""
        for b in (d.get("message") or {}).get("content") or []:
            if not isinstance(b, dict) or b.get("type") != "tool_use":
                continue
            inp = b.get("input") or {}
            if b.get("name") in ("Read", "Edit", "MultiEdit", "Write", "NotebookEdit"):
                fp = inp.get("file_path") or inp.get("notebook_path")
                if fp:
                    out.append(str(Path(cwd, fp).expanduser()) if not fp.startswith(("/", "~")) else str(Path(fp).expanduser()))
            elif b.get("name") == "Bash":
                for m in _CD.findall(inp.get("command") or ""):
                    t = m.strip("'\"")
                    if "$" not in t:
                        out.append(str(Path(cwd, t).expanduser()) if not t.startswith(("/", "~")) else str(Path(t).expanduser()))
    return out


def suggest(file, inbox_dirs):
    """The project root (git root outside the inbox) where most of a session's file work happened, or None."""
    from collections import Counter
    roots = Counter()
    for p in work_paths(file):
        if any(p == i or p.startswith(i.rstrip("/") + "/") for i in inbox_dirs):
            continue
        r = repo_root(p if Path(p).is_dir() else str(Path(p).parent))
        if r and "/." not in r and not any(r == i or i.startswith(r.rstrip("/") + "/") for i in inbox_dirs):
            roots[r] += 1
    if not roots:
        return None
    r, n = roots.most_common(1)[0]
    return r if n >= 3 and n * 2 > sum(roots.values()) else None


def inbox(dirs, limit=300):
    """Sessions of the inbox folders (and folders below them): one entry per session, newest first."""
    accs, out = account_map(), []
    dirs = [str(Path(d).expanduser()) for d in dirs]
    # ~/assistant -> /data/assistant: sessions started in either path count
    dirs = list(dict.fromkeys(dirs + [str(Path(d).resolve()) for d in dirs if Path(d).exists()]))
    for base, loc_acc in projects_dirs():
        ins = lambda d: any(d.name == encode(i) or d.name.startswith(encode(i) + "-") for i in dirs)
        # Sessions resumed inside a project: Claude Code writes a copy under the project
        # and leaves the original here. Skip the original when that copy is as new.
        elsewhere = {}
        for d in base.iterdir():
            if d.is_dir() and not ins(d):
                for g in d.glob("*.jsonl"):
                    elsewhere[g.stem] = max(elsewhere.get(g.stem, 0), g.stat().st_mtime)
        for d in base.iterdir():
            if not ins(d) or not d.is_dir():
                continue
            for f in d.glob("*.jsonl"):
                if elsewhere.get(f.stem, 0) >= f.stat().st_mtime:
                    continue
                cwd, entry = head(f)
                inb = next((i for i in dirs if cwd and (cwd == i or cwd.startswith(i.rstrip("/") + "/"))), None)
                if not inb or entry not in (None, "cli"):
                    continue
                c = parse(f)
                if not c["messages"]:
                    continue
                key = f"suggest:{f}"
                cache = _load_cache()
                sg = cache.get(key)
                if not sg or sg.get("size") != c["size"]:
                    sg = {"size": c["size"], "root": suggest(f, dirs)}
                    cache[key] = sg
                out.append({"id": f.stem, "file": str(f), "inbox": inb, "cwd": cwd, "title": c["title"],
                            "prompt": c["prompt"] or "(no prompt)", "last_activity": _iso(f.stat().st_mtime),
                            "tokens": c["tokens"], "account": loc_acc or accs.get(c["account_uuid"]),
                            "profile_account": loc_acc, "suggest": sg["root"]})
    _save_cache()
    out.sort(key=lambda r: r["last_activity"], reverse=True)
    return {"folders": dirs, "sessions": out[:limit]}


# ---------------------------------------------------------------- moving to another machine
def export(sid, source=None):
    """A session's files for `import_session` on another machine: {id, root, profile_account, files: {rel: b64}}."""
    import base64
    found = find_transcript(sid)
    if len(found) != 1:
        raise ValueError(f"session {sid}: {'not found' if not found else f'found {len(found)} times'}")
    src = found[0]
    files = {src.name: src}
    side = src.with_suffix("")
    if side.is_dir():
        files.update({str(f.relative_to(src.parent)): f for f in side.rglob("*") if f.is_file()})
    acc = next((a for base, a in projects_dirs() if src.parent.parent == base), None)
    return {"id": sid, "root": source or git_root(head_cwd(src) or ""), "profile_account": acc,
            "files": {k: base64.b64encode(f.read_bytes()).decode() for k, f in files.items()}}


def import_session(target, pkg, replace_if_prefix=False):
    """Write an exported session into ~/.claude/projects/<target>/ (cwd fields moved from its root to `target`).

    A session that exists here is an error, unless `replace_if_prefix`: then the copy here is replaced only
    by a longer one that extends it (it is a byte prefix of the new file after the cwd rewrite). The result
    has `status`: written, replaced, same (identical), newer-here (this copy is longer: kept) or
    both-changed (neither extends the other: kept).
    """
    import base64
    target = str(Path(target).expanduser())
    if not Path(target).is_dir():
        raise FileNotFoundError(f"folder {target} does not exist on this machine")
    d = Path.home() / ".claude/projects" / encode(target)
    have = find_transcript(pkg["id"])
    if (d / f"{pkg['id']}.jsonl") not in have and (d / f"{pkg['id']}.jsonl").exists():
        have.append(d / f"{pkg['id']}.jsonl")
    res = {"id": pkg["id"], "to": str(d / f"{pkg['id']}.jsonl"), "new_root": target, "rewritten": 0,
           "was_profile": pkg.get("profile_account"), "status": "written"}
    if have and not replace_if_prefix:
        raise ValueError(f"session {pkg['id']} already exists on this machine")
    if have:
        if len(have) > 1:
            raise ValueError(f"session {pkg['id']} exists {len(have)} times on this machine")
        old = have[0]
        d, res["to"] = old.parent, str(old)
        stage = old.with_name(old.name + ".new")
        stage.write_bytes(base64.b64decode(pkg["files"][f"{pkg['id']}.jsonl"]))
        if pkg.get("root"):
            res["rewritten"] = _rewrite(stage, stage, pkg["root"], target)
        mine, theirs = old.read_bytes(), stage.read_bytes()
        if mine == theirs:
            res["status"] = "same"
        elif not theirs.startswith(mine):
            res["status"] = "newer-here" if mine.startswith(theirs) else "both-changed"
        if res["status"] != "written":
            stage.unlink()
            return res
        res["status"] = "replaced"
        stage.replace(old)
    for rel, b64 in pkg["files"].items():
        if res["status"] == "replaced" and rel == f"{pkg['id']}.jsonl":
            continue
        dst = d / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(base64.b64decode(b64))
        if dst.suffix == ".jsonl" and pkg.get("root"):
            res["rewritten"] += _rewrite(dst, dst, pkg["root"], target)
    return res


def retire(sid):
    """After a copy to another machine: move the session's files into state/moved-backups (no second resumable copy)."""
    import shutil
    found = find_transcript(sid)
    if len(found) != 1:
        raise ValueError(f"session {sid}: {'not found' if not found else f'found {len(found)} times'}")
    src = found[0]
    bdir = core.state("moved-backups")
    bdir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(bdir / f"{sid}.jsonl.orig"))
    if src.with_suffix("").is_dir():
        shutil.move(str(src.with_suffix("")), str(bdir / f"{sid}.orig"))
    return {"id": sid, "backup": str(bdir / f"{sid}.jsonl.orig")}
