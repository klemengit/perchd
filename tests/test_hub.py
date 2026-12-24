"""Hub screens with fake hosts: the agent column and the flags of opened sessions."""

import asyncio
import json
from datetime import datetime, timezone

import pytest

from perchd import backend as hc
from perchd import core
from perchd import tui
from perchd.tui import AutorunApp, DataTable, FilterLine, KeyBar, ProjectScreen, Static

NOW = datetime.now(timezone.utc).isoformat(timespec="seconds")


def past(sid, harness):
    return {"id": sid, "harness": harness, "file": f"/none/{sid}.jsonl", "prompt": "p", "title": f"{harness} title", "last_activity": NOW,
            "tokens": 5, "cache_read": 0, "tokens_today": 0, "messages": 1, "account": None, "profile_account": None}


@pytest.fixture
def hub(home, monkeypatch):
    """run(harnesses of one folder) -> (home columns, home rows, project lines)."""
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
                return (*h, [r[1] for r in table(app)[1]])
        return asyncio.run(go())
    return run


def test_no_agent_column_with_claude_alone(hub):
    hcols, hrows, lines = hub(["claude"])
    assert "agent" not in hcols
    assert all(len(r) == len(hcols) for r in hrows)
    line = next(x for x in lines if "claude title" in x)
    assert "claude ·" not in line and line.startswith(" a ")  # no agent named; its row letter


def test_agent_column_with_another_agent(hub):
    hcols, hrows, lines = hub(["claude", "agy"])
    assert [r[hcols.index("agent")] for r in hrows if r[0] == "app"] == ["claude agy"]
    assert [x.split()[3:4] for x in lines if " title" in x] == [["claude"], ["agy"]]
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
    """/ then text: up/down and alt+j/k move in the results, Enter opens the selected one."""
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
            await pilot.press("alt+k", "alt+j")
            assert app.screen.query_one("#filter").value == "alp"  # the moves typed nothing
            await pilot.press("enter")
            await pilot.pause(0.1)
            return first, second
    first, second = asyncio.run(go())
    assert {first, second} == {"local:/p/alpha", "local:/p/alps"} and opened == [second]


def test_filter_line_count_and_hidden_when_empty(home, monkeypatch):
    """The filter line is hidden until /, counts the matches and hides again on Esc, on both list screens."""
    async def snapshot(self):
        return {"doc": None, "apps": {}, "terminals": []}
    monkeypatch.setattr(hc.HcBackend, "snapshot", snapshot)
    (home.parent / "perchd/config/hosts.toml").write_text('hosts = ["local"]\n')
    status = core.status("local")

    async def call(self, host, *args, **kw):
        if args[:1] == ("status",):
            return True, json.dumps(status)
        if args[:2] == ("sessions", "--recent"):
            return True, json.dumps([{"path": p, "last_activity": NOW, "sessions": 1}
                                     for p in ("/p/alpha", "/p/alps", "/p/beta")])
        return False, "not faked"
    monkeypatch.setattr(AutorunApp, "call", call)

    async def go():
        app = AutorunApp()
        async with app.run_test(size=(160, 40)) as pilot:
            await pilot.pause(0.5)
            for screen in ("home", "inbox"):
                if screen == "inbox":
                    await pilot.press("i")
                    await pilot.pause(0.2)
                line = app.screen.query_one(FilterLine)
                count = line.query_one("#filter-count", Static)
                assert not line.display
                await pilot.press("slash", "a", "l")
                await pilot.pause(0.2)
                assert line.display
                assert str(count.render()).strip() == ("2 of 3 match" if screen == "home" else "0 of 0 match")
                assert "type filter" in app.screen.query_one(KeyBar).render().plain
                await pilot.press("escape")  # stops typing, the filter stays
                await pilot.pause(0.2)
                assert line.display and "type filter" not in app.screen.query_one(KeyBar).render().plain
                await pilot.press("escape")  # clears it
                await pilot.pause(0.2)
                assert not line.display and "type filter" not in app.screen.query_one(KeyBar).render().plain
                await pilot.press("slash")
                await pilot.pause(0.1)
                app.screen.query_one(tui.DataTable).focus()  # left empty: hidden again
                await pilot.pause(0.2)
                assert not line.display
    asyncio.run(go())


def test_esc_stops_typing_then_clears(home, monkeypatch):
    """nvim style: Esc leaves the filter field but keeps the filter (j/k act on the results); Esc again clears."""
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

    async def go():
        app = AutorunApp()
        async with app.run_test(size=(160, 40)) as pilot:
            await pilot.pause(0.5)
            await pilot.press("slash", "a", "l", "p", "escape")
            await pilot.pause(0.2)
            s = app.screen
            kept = (s.query_text, s.query_one("#filter").has_focus)
            await pilot.press("j")  # a normal-mode key: moves, types nothing
            moved = (s.query_one("#filter").value, s.space()["key"])
            await pilot.press("escape")
            await pilot.pause(0.2)
            return kept, moved, s.query_text, s.query_one(FilterLine).display
    kept, moved, after, shown = asyncio.run(go())
    assert kept == ("alp", False)
    assert moved[0] == "alp" and moved[1] in ("local:/p/alpha", "local:/p/alps")
    assert after == "" and not shown


def fake_hub(home, monkeypatch, sessions, extra=None):
    """One folder /p/app with `sessions`; `extra` edits the status of this machine."""
    async def snapshot(self):
        return {"doc": None, "apps": {}, "terminals": []}
    monkeypatch.setattr(hc.HcBackend, "snapshot", snapshot)
    (home.parent / "perchd/config/hosts.toml").write_text('hosts = ["local"]\n')
    status = {**core.status("local"), **(extra or {})}

    async def call(self, host, *args, **kw):
        if args[:1] == ("status",):
            return True, json.dumps(status)
        if args[:2] == ("sessions", "--recent"):
            return True, json.dumps([{"path": "/p/app", "last_activity": NOW, "sessions": len(sessions)}])
        if args[:2] == ("sessions", "--json") and len(args) > 2:
            return True, json.dumps(sessions)
        return False, "not faked"
    monkeypatch.setattr(AutorunApp, "call", call)


def test_project_row_letters_open_and_c_shows_older(home, monkeypatch):
    """A row's letter opens it; the action keys are no letters; c unfolds the older past sessions."""
    sessions = [{**past(f"s{i}", "claude"), "title": f"title {i}"} for i in range(8)]
    fake_hub(home, monkeypatch, sessions)
    opened = []
    monkeypatch.setattr(AutorunApp, "resume", lambda self, key, s: opened.append(s["id"]))
    assert not set(ProjectScreen.LETTERS) & set("ntKNMTmruweLARvcjklhq")

    async def go():
        app = AutorunApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.5)
            app.push_screen(ProjectScreen("local:/p/app"))
            await pilot.pause(0.5)
            scr = app.screen
            t = scr.query_one(DataTable)

            def lines():
                return [(str(t.get_row_at(i)[0]), str(t.get_row_at(i)[1])) for i in range(t.row_count)]
            folded = lines()
            assert scr.selected()["past"]["id"] == "s0"  # the cursor starts below the group rule
            await pilot.press("d", "j")
            await pilot.pause(0.1)
            bars = [text for mark, text in lines() if mark == "▌"]
            await pilot.press("c")
            await pilot.pause(0.1)
            return folded, bars, lines()
    folded, bars, unfolded = asyncio.run(go())
    assert opened == ["s2"]
    assert len(bars) == 1 and "title 3" in bars[0]
    assert "past ───" in folded[0][1] and "2 more · c shows them" in folded[-1][1]
    assert sum("title " in text for _, text in folded) == 6 and sum("title " in text for _, text in unfolded) == 8


def test_budget_groups_and_adjusts(home, monkeypatch):
    """One group per account under a rule; - and + change the day under the cursor, tab goes on."""
    def account(email):
        days = [{"day": i + 1, "weekday": d, "cap": 10.0, "allowed": 10.0 * (i + 1), "today": i == 1,
                 "past": i < 2, "spent": 1.0 if i < 2 else None} for i, d in enumerate(core.DAYS)]
        return {"email": email, "alias": "", "days": days, "cap_sum": 70.0, "week_used": 2,
                "allowed": 20.0, "reset": None}
    fake_hub(home, monkeypatch, [], {"budget": [account("a@x"), account("b@x")]})
    caps = []
    monkeypatch.setattr(AutorunApp, "set_cap", lambda self, email, day, value: caps.append((email, day, value)))

    async def go():
        app = AutorunApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.5)
            await pilot.press("b")
            await pilot.pause(0.3)
            text = app.screen.focused.render().plain
            await pilot.press("plus", "tab", "j", "minus")
            return text
    text = asyncio.run(go())
    assert "used 2% of 20% so far" in text and "▌   " in text and "allowances sum 70% / 100%" in text
    assert caps == [("a@x", 2, 11.0), ("b@x", 3, 9.0)]


@pytest.mark.parametrize("old,marked", [(False, True), (True, True), (False, False)])
def test_autorun_section_lists_running_agents(home, monkeypatch, old, marked):
    """The running agents and the main session's last call; nothing from a perchd without `activity`."""
    run = {"project": "app", "session_id": "s-run", "started": NOW}
    agent = {"model": "claude-sonnet-5-5", "tool": "Bash", "detail": "python " + "x" * 300, "at": NOW}
    activity = {"agents": [{**agent, "desc": f"agent {i}", "state": "running"} for i in range(7)]
                + [{**agent, "desc": "old one", "state": "done"}],
                "main": {"tool": "Read", "detail": "a.py", "at": NOW}}
    project = {"name": "app", "path": "/p/app", "roadmap": "ROADMAP.md", "account": "auto", "priority": 50,
               "marked": marked, "paused": False, "state": "running", "blocked": None, "done": 1, "total": 2}
    fake_hub(home, monkeypatch, [], {"projects": [project], "running": run, "runs": [run]})
    base = AutorunApp.call

    async def call(self, host, *args, **kw):
        if args[:1] == ("show",):
            return True, json.dumps({"running": run if old else {**run, "activity": activity}})
        return await base(self, host, *args, **kw)
    monkeypatch.setattr(AutorunApp, "call", call)

    async def go():
        app = AutorunApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause(0.5)
            app.push_screen(ProjectScreen("local:/p/app"))
            await pilot.pause(0.8)
            return app.screen.query_one("#strip", Static).render().plain
    text = asyncio.run(go())
    assert "running" in text and "disabled" not in text  # also a run by hand on an unmarked project
    if old:
        assert "agents" not in text and "main" not in text
        return
    assert "agents  7 running · 1 done" in text and "+2 more" in text and "old one" not in text
    assert "main    last: Read a.py" in text
    assert all(len(line) <= 99 for line in text.split("\n")[1:])


def test_unmarked_project_screen_says_off_and_r_runs_it(home, monkeypatch):
    """No "disabled" state: an unmarked project shows the off line, and `r` still starts it."""
    project = {"name": "app", "path": "/p/app", "roadmap": "ROADMAP.md", "account": "auto", "priority": 50,
               "enabled": True, "marked": False, "paused": False, "state": "off", "blocked": None,
               "done": 0, "total": 0, "sync": ""}
    fake_hub(home, monkeypatch, [], {"projects": [project], "running": None, "runs": []})
    sent = []
    monkeypatch.setattr(AutorunApp, "send", lambda self, h, *args, **kw: sent.append((h, *args)))

    async def go():
        app = AutorunApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause(0.5)
            app.push_screen(ProjectScreen("local:/p/app"))
            await pilot.pause(0.8)
            text = app.screen.query_one("#strip", Static).render().plain
            await pilot.press("r")
            await pilot.pause(0.3)
            return text
    text = asyncio.run(go())
    assert "off for this project · m marks it for autorun" in text and "disabled" not in text
    assert ("local", "run-now", "app") in sent
