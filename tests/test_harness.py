"""The agy adapter, the merged session lists and the live-session maps."""

import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

from perchd import harness
from perchd.harness import Agy, Claude, agy_time, workspace

from conftest import claude_transcript, make_agy, uri

A1, A2, A3, A4, A5, A6 = (f"0000000{i}-aaaa-bbbb-cccc-dddddddddddd" for i in range(1, 7))


def agy_stamp(dt, digits=9):
    """agy's time format: UTC, space, a fraction of `digits` digits."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") + "." + "123456789"[:digits] + "+00:00"


def ago(**kw):
    return datetime.now(timezone.utc) - timedelta(**kw)


@pytest.fixture
def agy_home(home):
    proj = home / "proj"
    (proj / ".git").mkdir(parents=True)
    (proj / "sub dir").mkdir()
    ms = int(ago(hours=3).timestamp() * 1000)
    convs = [
        dict(id=A1, title="Fix the parser", uris=[uri(proj / "sub dir")], time=agy_stamp(ago(hours=1))),
        dict(id=A2, title="", uris=[uri(proj)], time=agy_stamp(ago(hours=2), 8)),       # in history, no title yet
        dict(id=A3, title="helper", uris=[uri(proj)], time=agy_stamp(ago(hours=1)), depth=1, parent=A1),  # sub-agent
        dict(id=A4, title="agy -p run", uris=[uri(proj)], time=agy_stamp(ago(minutes=5))),  # not typed into
        dict(id=A5, title="gone", uris=[uri(proj)], time=agy_stamp(ago(hours=1)), db=False),  # no conversation db
        dict(id=A6, title="One shot", preview="Quick question about X", uris=[uri(proj)],
             time=agy_stamp(ago(days=30))),  # one prompt, never got an id in history; old
    ]
    hist = [
        {"display": "/model", "timestamp": ms, "workspace": str(proj / "sub dir"), "type": "slash_command"},
        {"display": "  fix the parser please \nsecond line", "timestamp": ms + 1, "workspace": str(proj / "sub dir")},
        {"display": "/effort", "timestamp": ms + 2, "workspace": str(proj / "sub dir"), "conversationId": A1,
         "type": "slash_command"},
        {"display": "and add a test", "timestamp": ms + 3, "workspace": str(proj / "sub dir"), "conversationId": A1},
        {"display": "first of A2", "timestamp": ms + 4, "workspace": str(proj)},
        {"display": "more A2", "timestamp": ms + 5, "workspace": str(proj), "conversationId": A2},
        {"display": "sub-agent prompt", "timestamp": ms + 6, "workspace": str(proj), "conversationId": A3},
        {"display": "gone prompt", "timestamp": ms + 7, "workspace": str(proj), "conversationId": A5},
        {"display": "Quick question about X", "timestamp": ms - 10**9, "workspace": str(proj)},
    ]
    make_agy(home, convs, hist)
    return home


def test_interactive_filter_and_drops(agy_home):
    ids = [s["id"] for s in Agy().all_sessions()]
    assert ids == [A1, A2, A6]  # newest first; -p run, sub-agent and missing db left out


def test_prompts_titles_and_paths(agy_home):
    by = {s["id"]: s for s in Agy().all_sessions()}
    a1 = by[A1]
    assert a1["cwd"] == str(agy_home / "proj/sub dir")  # %20 unquoted
    assert a1["prompt"] == "fix the parser please"  # the id-less first prompt, slash commands skipped
    assert a1["prompts"] == ["fix the parser please \nsecond line", "and add a test"]
    assert a1["title"] == "Fix the parser" and a1["harness"] == "agy"
    assert by[A2]["title"] is None and by[A2]["prompt"] == "first of A2"
    assert by[A6]["prompt"] == "Quick question about X"
    for key in ("tokens", "cache_read", "tokens_today", "messages", "file", "account", "profile_account"):
        assert key in a1
    assert a1["tokens"] == 0 and a1["file"] is None


def test_time_normalisation():
    t9 = agy_time("2026-12-15 14:11:13.090563973+00:00")
    t8 = agy_time("2026-12-15 14:11:13.90760512+00:00")
    assert t9 == datetime(2026, 12, 15, 14, 11, 13, 90563, tzinfo=timezone.utc).timestamp()
    assert t8 == datetime(2026, 12, 15, 14, 11, 13, 907605, tzinfo=timezone.utc).timestamp()
    assert agy_time("2026-12-15 14:11:13+00:00") is not None
    assert agy_time("") is None and agy_time("garbage") is None


def test_last_activity_in_configured_zone(agy_home):
    s = Agy().all_sessions()[0]
    assert s["last_activity"].endswith("+00:00") and "." not in s["last_activity"]  # like sessions._iso


def test_workspace_uri():
    assert workspace('["file:///home/x/My%20Proj", "file:///other"]') == "/home/x/My Proj"
    assert workspace("[]") == "" and workspace(None) == ""


def test_recent_and_folder_agree(agy_home):
    root = str(agy_home / "proj")
    rec = Agy().recent(14)
    assert rec == [{"path": root, "last_activity": rec[0]["last_activity"], "sessions": 2}]  # A6 is too old
    assert [s["id"] for s in Agy().list_sessions(root)] == [A1, A2, A6]  # the subfolder session too
    assert [s["id"] for s in Agy().list_sessions(root, limit=1)] == [A1]


def test_schema_drift_degrades(home, capsys):
    d = home / ".gemini/antigravity-cli"
    d.mkdir(parents=True)
    import sqlite3
    sqlite3.connect(d / "conversation_summaries.db").execute("CREATE TABLE other (x)").connection.commit()
    assert Agy().all_sessions() == []
    assert "agy" in capsys.readouterr().err


def test_never_writes(agy_home):
    d = agy_home / ".gemini/antigravity-cli"
    before = {p: p.stat().st_mtime_ns for p in d.rglob("*")}
    Agy().all_sessions()
    harness.recent(14)
    assert {p: p.stat().st_mtime_ns for p in d.rglob("*")} == before


def test_enabled(home):
    assert [h.name for h in harness.enabled({})] == ["claude"]  # no agy state here
    make_agy(home, [], [])
    assert [h.name for h in harness.enabled({})] == ["claude", "agy"]
    assert [h.name for h in harness.enabled({"agy_enabled": False})] == ["claude"]


# ---------------------------------------------------------------- merged over harnesses
def test_merged_recent(agy_home):
    root = str(agy_home / "proj")
    claude_transcript(agy_home, root, "c1", mtime=time.time() - 30 * 60)
    rows = harness.recent(14)
    assert len(rows) == 1
    r = rows[0]
    assert r["path"] == root and r["sessions"] == 3 and sorted(r["harnesses"]) == ["agy", "claude"]
    assert r["last_activity"] == sorted([x["last_activity"] for x in rows], reverse=True)[0]
    claude_only = harness.recent(14, only="claude")
    assert claude_only[0]["sessions"] == 1


def test_merged_list_sorted_and_complete(agy_home):
    root = str(agy_home / "proj")
    claude_transcript(agy_home, root, "c1", mtime=time.time() - 90 * 60)  # between A1 (1 h) and A2 (2 h)
    rows = harness.list_sessions(root, 10)
    assert [r["id"] for r in rows] == [A1, "c1", A2, A6]
    assert [r["harness"] for r in rows] == ["agy", "claude", "agy", "agy"]
    for r in rows:
        assert {"tokens", "cache_read", "messages", "prompt", "file", "account", "profile_account"} <= r.keys()


def run_cli(monkeypatch, capsys, *args):
    from perchd import cli
    monkeypatch.setattr(sys, "argv", ["perchd", *args])
    cli.main()
    return json.loads(capsys.readouterr().out)


def test_cli_harness_is_opt_in(agy_home, monkeypatch, capsys):
    root = str(agy_home / "proj")
    claude_transcript(agy_home, root, "c1", mtime=time.time() - 60)
    old = run_cli(monkeypatch, capsys, "sessions", "--recent", "14", "--json")
    assert old == [{"path": root, "last_activity": old[0]["last_activity"], "sessions": 1}]  # as before: Claude only
    new = run_cli(monkeypatch, capsys, "sessions", "--recent", "14", "--json", "--harness", "all")
    assert new[0]["sessions"] == 3 and "agy" in new[0]["harnesses"]
    old = run_cli(monkeypatch, capsys, "sessions", root, "--json")
    assert [r["id"] for r in old] == ["c1"] and "harness" not in old[0]
    new = run_cli(monkeypatch, capsys, "sessions", root, "--json", "--harness", "all")
    assert [r["harness"] for r in new][:2] == ["claude", "agy"]


# ---------------------------------------------------------------- argv
def test_argv():
    assert Agy().argv({}, ["--dangerously-skip-permissions"], "X") == ["agy", "--dangerously-skip-permissions", "--resume", "X"]
    assert Agy().argv({"agy_cmd": "/home/u/.local/bin/agy"}, []) == ["/home/u/.local/bin/agy"]
    assert Claude().argv({}, ["--dangerously-skip-permissions"], "Y") == ["claude", "--dangerously-skip-permissions",
                                                                          "--resume", "Y"]


def test_argv_session():
    assert Agy().argv_session(["agy", "--conversation", "X"]) == "X"
    assert Agy().argv_session(["agy", "-r", "X"]) == "X"
    assert Agy().argv_session(["agy", "--resume=X"]) == "X"
    assert Claude().argv_session(["claude", "--dangerously-skip-permissions"]) is None
    assert Claude().argv_session(["claude", "--resume", "Y"]) == "Y"


def test_of_terminal():
    assert harness.of_terminal("claude-code") == "claude"
    assert harness.of_terminal("antigravity") == "agy"
    assert harness.of_terminal(None, "/home/u/.local/bin/agy") == "agy"
    assert harness.of_terminal("something-else", "vim") is None


# ---------------------------------------------------------------- live maps (a real child process)
@pytest.fixture
def child(tmp_path):
    procs = []

    def start(path):
        p = subprocess.Popen([sys.executable, "-c", "import sys, time; f = open(sys.argv[1]); time.sleep(60)", str(path)])
        procs.append(p)
        for _ in range(100):  # until it holds the file open
            try:
                if any(str(path) in str(x.readlink()) for x in (__import__("pathlib").Path(f"/proc/{p.pid}/fd")).iterdir()):
                    break
            except OSError:
                pass
            time.sleep(0.02)
        return p
    yield start
    for p in procs:
        p.kill()
        p.wait()


def test_agy_live_ids(agy_home, child, monkeypatch):
    lock = agy_home / ".gemini/antigravity-cli/presence" / f"{A1}.lock"
    lock.write_text("")
    p = child(lock)
    comm = open(f"/proc/{p.pid}/comm").read().strip()
    monkeypatch.setattr(Agy, "argv0", (comm,))
    assert Agy().live_ids().get(str(p.pid)) == A1


def test_claude_live_ids(home, child):
    p = child(home)  # any open file: only the process start time matters
    d = home / ".claude/sessions"
    d.mkdir(parents=True)
    start = harness.proc_start(p.pid)
    (d / f"{p.pid}.json").write_text(json.dumps({"pid": p.pid, "sessionId": "S-now", "procStart": start}))
    (d / "999999999.json").write_text(json.dumps({"pid": 999999999, "sessionId": "S-dead", "procStart": "1"}))
    (d / f"{p.pid}.abc.key").write_text("x")
    assert Claude().live_ids() == {str(p.pid): "S-now"}
    (d / f"{p.pid}.json").write_text(json.dumps({"pid": p.pid, "sessionId": "S-old", "procStart": "1"}))
    assert Claude().live_ids() == {}  # a file from an older process with the same pid


# ---------------------------------------------------------------- rows of an older perchd, config
def test_legacy_rows_are_claude():
    assert harness.get(None) is harness.CLAUDE
    assert harness.get({"id": "x"}.get("harness")).caps >= {"transcript", "move"}
    unknown = harness.get("codex")
    assert unknown.name == "codex" and not unknown.caps


def test_status_lists_harnesses_and_agy_args(agy_home, monkeypatch):
    from perchd import core
    monkeypatch.setattr(core, "sample", lambda cfg, force=False: {})
    cfg = core.load_config()
    cfg["projects"]["p"] = {**core.PROJECT_DEFAULTS, "path": str(agy_home / "proj"), "agy_args": ["--x"]}
    core.save_config(cfg)
    st = core.status()
    assert st["harnesses"]["agy"]["enabled"] and st["config"]["agy_cmd"] == "agy"
    assert st["projects"][0]["agy_args"] == ["--x"]


def test_running_placeholder_time_uses_db_mtime(home, monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    from perchd import core
    monkeypatch.setattr(core, "_zone", None)
    monkeypatch.setattr(core, "load_config", lambda: {**core.DEFAULTS, "timezone": "America/New_York", "projects": {}})
    proj = home / "proj"
    (proj / ".git").mkdir(parents=True)
    d = make_agy(home, [dict(id=A1, title="running", uris=[uri(proj)], time="0001-01-01 00:00:00+00:00")],
                 [{"display": "go", "timestamp": 1, "workspace": str(proj), "conversationId": A1}])
    now = time.time()
    import os
    os.utime(d / "conversations" / f"{A1}.db", (now, now))
    try:
        assert agy_time("0001-01-01 00:00:00+00:00") is None
        ss = Agy().all_sessions()
        assert [s["id"] for s in ss] == [A1] and abs(ss[0]["epoch"] - now) < 1
        assert ss[0]["last_activity"].endswith("-05:00")
        assert [r["path"] for r in Agy().recent(1)] == [str(proj)]
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_live_ids_carry_parents(home, child):
    p = child(home)
    d = home / ".claude/sessions"
    d.mkdir(parents=True)
    (d / f"{p.pid}.json").write_text(json.dumps({"pid": p.pid, "sessionId": "S", "procStart": harness.proc_start(p.pid)}))
    import os
    got = harness.live_ids({})[str(p.pid)]
    assert got["session_id"] == "S" and got["ppids"][0] == str(os.getpid())
