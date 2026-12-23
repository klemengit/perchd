"""Hub screens with fake hosts: the agent column and the flags of opened sessions."""

import asyncio
import json
from datetime import datetime, timezone

import pytest

from perchd import backend as hc
from perchd import core
from perchd.tui import AutorunApp, DataTable, ProjectScreen

NOW = datetime.now(timezone.utc).isoformat(timespec="seconds")


def past(sid, harness):
    return {"id": sid, "harness": harness, "file": f"/none/{sid}.jsonl", "prompt": "p", "title": f"{harness} title", "last_activity": NOW,
            "tokens": 5, "cache_read": 0, "tokens_today": 0, "messages": 1, "account": None, "profile_account": None}


@pytest.fixture
def hub(home, monkeypatch):
    """run(harnesses of one folder) -> (home columns, home rows, project columns, project rows)."""
    async def snapshot(self):
        return {"doc": None, "apps": {}, "terminals": []}
    monkeypatch.setattr(hc.HcBackend, "snapshot", snapshot)
    (home.parent / "perchd/config/hosts.toml").write_text('hosts = ["local"]\n')

    status = core.status("local")

    def table(app):
        t = app.screen.query_one(DataTable)
        return [str(c.label) for c in t.ordered_columns], [[str(x) for x in t.get_row_at(i)] for i in range(t.row_count)]

    def run(names):
        async def call(self, host, *args, **kw):
            if args[:1] == ("status",):
                return True, json.dumps(status)
            if args[:2] == ("sessions", "--recent"):
                return True, json.dumps([{"path": "/p/app", "last_activity": NOW, "sessions": 1, "harnesses": names}])
            if args[:2] == ("sessions", "--json") and len(args) > 2:
                return True, json.dumps([past(f"s-{n}", n) for n in names])
            if args[:1] == ("inbox",):
                return True, json.dumps({"folders": ["/inbox"], "sessions": [
                    {"id": "i1", "inbox": "/inbox", "title": "app question", "prompt": "q", "last_activity": NOW}]})
            return False, "not faked"
        monkeypatch.setattr(AutorunApp, "call", call)

        async def go():
            app = AutorunApp()
            async with app.run_test(size=(160, 40)) as pilot:
                for _ in range(10):
                    await pilot.pause(0.05)
                app.screen.query_text = "app"  # the inbox hit shows above the projects
                app.screen.refresh_view()
                h = table(app)
                app.push_screen(ProjectScreen("local:/p/app"))
                for _ in range(10):
                    await pilot.pause(0.05)
                return (*h, *table(app))
        return asyncio.run(go())
    return run


def test_no_agent_column_with_claude_alone(hub):
    hcols, hrows, pcols, prows = hub(["claude"])
    assert "agent" not in hcols and "agent" not in pcols
    assert all(len(r) == len(hcols) for r in hrows) and all(len(r) == len(pcols) for r in prows)
    assert any("claude title" in r[pcols.index("session")] for r in prows)


def test_agent_column_with_another_agent(hub):
    hcols, hrows, pcols, prows = hub(["claude", "agy"])
    assert [r[hcols.index("agent")] for r in hrows if r[0] == "app"] == ["claude agy"]
    assert sorted(r[pcols.index("agent")] for r in prows) == ["agy", "claude"]
    hit = next(r for r in hrows if r[0] == "app question")
    assert hit[hcols.index("agent")] == "" and hit[hcols.index("live")] == "closed"


def test_sessions_open_with_the_projects_claude_args(home):
    path = home / "app"
    path.mkdir()
    cfg = core.load_config()
    cfg["projects"] = {"app": {**core.PROJECT_DEFAULTS, "path": str(path), "claude_args": ["--permission-mode", "plan"]}}
    core_load, core.load_config = core.load_config, lambda: cfg
    try:
        st = core.status("local")
    finally:
        core.load_config = core_load
    app = AutorunApp()
    key = app.entry(None, str(path))["key"]
    app.data["local"] = {"status": json.loads(json.dumps(st)), "ok": True, "error": None}
    assert app.session_argv(key, {"id": "S"}) == ["claude", "--permission-mode", "plan", "--resume", "S"]


def test_filter_moves_and_opens_while_typing(home, monkeypatch):
    """/ then text: up/down and ctrl+n/p move in the results, Enter opens the selected one."""
    async def snapshot(self):
        return {"doc": None, "apps": {}, "terminals": []}
    monkeypatch.setattr(hc.HcBackend, "snapshot", snapshot)
    (home.parent / "perchd/config/hosts.toml").write_text('hosts = ["local"]\n')
    status = core.status("local")
    folders = ["/p/alpha", "/p/alps", "/p/beta"]

    async def call(self, host, *args, **kw):
        if args[:1] == ("status",):
            return True, json.dumps(status)
        if args[:2] == ("sessions", "--recent"):
            return True, json.dumps([{"path": p, "last_activity": NOW, "sessions": 1} for p in folders])
        return False, "not faked"
    monkeypatch.setattr(AutorunApp, "call", call)
    opened = []
    monkeypatch.setattr(AutorunApp, "open_latest", lambda self, key: opened.append(key))

    async def go():
        app = AutorunApp()
        async with app.run_test(size=(160, 40)) as pilot:
            await pilot.pause(0.5)
            await pilot.press("slash", "a", "l", "p")
            await pilot.pause(0.2)
            first = app.screen.space()["key"]
            await pilot.press("down")
            second = app.screen.space()["key"]
            await pilot.press("ctrl+p", "ctrl+n")
            assert app.screen.query_one("#filter").value == "alp"  # the moves typed nothing
            await pilot.press("enter")
            await pilot.pause(0.1)
            return first, second
    first, second = asyncio.run(go())
    assert {first, second} == {"local:/p/alpha", "local:/p/alps"} and opened == [second]
