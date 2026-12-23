"""Shared fixtures: a fake home with Claude Code and agy state, perchd state kept in tmp_path."""

import json
import os
import sqlite3
from pathlib import Path

import pytest

from perchd import core, sessions


@pytest.fixture
def home(tmp_path, monkeypatch):
    """HOME, PERCHD_HOME and the cswap dir under tmp_path; caches reset; zone fixed to UTC."""
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("PERCHD_HOME", str(tmp_path / "perchd"))
    monkeypatch.setattr(sessions, "CSWAP_DIR", h / ".local/share/claude-swap")
    monkeypatch.setattr(sessions, "_cache", None)
    (tmp_path / "perchd/config").mkdir(parents=True)
    (tmp_path / "perchd/config/config.toml").write_text('timezone = "UTC"\n')
    monkeypatch.setattr(core, "_zone", None)
    return h


SCHEMA = ("CREATE TABLE conversation_summaries (conversation_id text, title text NOT NULL DEFAULT '',"
          " preview text NOT NULL DEFAULT '', last_modified_time datetime NOT NULL, workspace_uris text NOT NULL,"
          " source text NOT NULL DEFAULT '', parent_conversation_id text NOT NULL DEFAULT '',"
          " nesting_depth integer NOT NULL DEFAULT 0, PRIMARY KEY (conversation_id))")


def make_agy(home, convs, history):
    """Write agy state: `convs` = [dict(id, title, preview, uris, time, depth, parent, db)], `history` = entries."""
    d = home / ".gemini/antigravity-cli"
    (d / "conversations").mkdir(parents=True, exist_ok=True)
    (d / "presence").mkdir(exist_ok=True)
    con = sqlite3.connect(d / "conversation_summaries.db")
    con.execute(SCHEMA)
    for c in convs:
        con.execute("INSERT INTO conversation_summaries (conversation_id, title, preview, last_modified_time,"
                    " workspace_uris, parent_conversation_id, nesting_depth) VALUES (?,?,?,?,?,?,?)",
                    (c["id"], c.get("title", ""), c.get("preview", ""), c["time"], json.dumps(c["uris"]),
                     c.get("parent", ""), c.get("depth", 0)))
        if c.get("db", True):
            (d / "conversations" / f"{c['id']}.db").write_bytes(b"")
    con.commit()
    con.close()
    (d / "history.jsonl").write_text("".join(json.dumps(e) + "\n" for e in history))
    return d


def claude_transcript(home, cwd, sid, ts="2026-12-14T10:00:00Z", prompt="hello claude", mtime=None):
    """One interactive Claude Code transcript for `cwd`."""
    d = home / ".claude/projects" / sessions.encode(cwd)
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{sid}.jsonl"
    lines = [{"type": "user", "cwd": cwd, "entrypoint": "cli", "timestamp": ts,
              "message": {"role": "user", "content": prompt}},
             {"type": "assistant", "timestamp": ts, "message": {"id": "m1", "content": [{"type": "text", "text": "hi"}],
                                                               "usage": {"input_tokens": 5, "output_tokens": 7}}}]
    f.write_text("".join(json.dumps(x) + "\n" for x in lines))
    if mtime is not None:
        os.utime(f, (mtime, mtime))
    return f


def uri(path):
    return "file://" + Path(path).as_posix().replace(" ", "%20")


@pytest.fixture(autouse=True)
def made_up_folders_exist(monkeypatch):
    """Test folders are made-up paths; folder_rows drops local folders that are gone."""
    from perchd import folders
    monkeypatch.setattr(folders, "exists", lambda path: True)
