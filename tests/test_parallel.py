"""Several autoruns at once: per-project locks, max_parallel_runs, the older machine-wide lock."""

import asyncio
import fcntl
import json
import subprocess
import sys
import threading
import time

import pytest
from textual.widgets import DataTable

from perchd import cli, core, folders
from perchd.admin import SettingsScreen
from perchd.tui import AutorunApp, Overview
from test_hub import NOW, fake_hub

ACC = {"email": "a@x", "number": "1", "d7": 1.0, "h5": 1.0, "d7_reset": None}


@pytest.fixture
def machine(home, monkeypatch):
    """Three projects a, b, c; a fake cswap whose "claude" sleeps until it is stopped."""
    cswap = home / "cswap"
    cswap.write_text("#!/bin/sh\nexec sleep 30\n")
    cswap.chmod(0o755)
    monkeypatch.setattr(core, "sample", lambda cfg, force=False: {"a@x": {**ACC, "alias": "", "disabled": False}})
    monkeypatch.setattr(core, "ensure_path", lambda *a, **k: None)
    cfg = core.load_config()
    cfg.update(cswap_cmd=str(cswap), start_time="00:00", end_time="00:00")
    for n in "abc":
        (home / n).mkdir()
        cfg["projects"][n] = {**core.PROJECT_DEFAULTS, "path": str(home / n)}
    core.save_config(cfg)
    threads = []

    def start(name, **over):
        out = []
        t = threading.Thread(target=lambda: out.append(core.run_project({**core.load_config(), **over}, ACC, name)))
        t.start()
        threads.append((t, name, out))
        deadline = time.monotonic() + 10
        while not any(r.get("session_id") and r["project"] == name for r in core.runs_now()):
            assert time.monotonic() < deadline and t.is_alive(), f"{name} did not start: {out}"
            time.sleep(0.05)
        return t, out

    monkeypatch.setattr(core.subprocess, "Popen", fast_popen(subprocess.Popen))
    yield start
    for t, name, _ in threads:
        if t.is_alive():
            core._run_file(name, ".stop").write_text("x")
    for t, *_ in threads:
        t.join(20)
        assert not t.is_alive()


def fast_popen(real):
    """Popen whose wait(timeout=5) of the watchdog loop returns after 0.1 s, so stop requests act at once."""
    class Fast(real):
        def wait(self, timeout=None):
            return super().wait(0.1 if timeout == 5 else timeout)
    return Fast


def decision(only=None, **over):
    cfg = {**core.load_config(), **over}
    return core.decide(cfg, {"a@x": {**ACC, "alias": "", "disabled": False}}, core.now(cfg), only)


def test_two_run_and_a_third_is_refused(machine, capsys):
    machine("a")
    machine("b")
    assert [r["project"] for r in core.runs_now()] == ["a", "b"]
    assert core.running()["project"] == "a"
    why = "running: a, b (max_parallel_runs = 2)"
    assert decision()[2] == why and decision("c")[2] == why and core.can_start("c") == (False, why)
    assert core.run_project(core.load_config(), ACC, "c") is None
    assert why in capsys.readouterr().out


def test_same_project_never_twice(machine, capsys):
    machine("a")
    assert decision("a", max_parallel_runs=5)[2] == "already running a"
    assert core.run_project({**core.load_config(), "max_parallel_runs": 5}, ACC, "a") is None
    assert "already running a" in capsys.readouterr().out
    assert decision(max_parallel_runs=5)[1] in ("b", "c")


def test_max_one(machine):
    machine("a", max_parallel_runs=1)
    assert decision(max_parallel_runs=1)[1] is None
    assert core.stop_run("b") == "the running run is a, not b"
    assert core.stop_run() == "stopped a"
    assert core.runs_now() == [] and core.stop_run() == "no run is going"
    rec = core.runs("a")[-1]
    assert rec["stopped"] == "stopped by hand" and rec["parallel"] == []


def test_stop_needs_a_name_and_records_name_each_other(machine, monkeypatch, capsys):
    ta, _ = machine("a")
    machine("b")
    with pytest.raises(ValueError, match="running: a, b; give a project name"):
        core.stop_run()
    monkeypatch.setattr(sys, "argv", ["perchd", "stop-run"])
    with pytest.raises(SystemExit, match="give a project name"):
        cli.main()
    assert core.stop_run("c") == "c is not running; running: a, b"
    s = core.status("local")
    assert s["running"]["project"] == "a" and [r["project"] for r in s["runs"]] == ["a", "b"]
    assert all(r["limits"] for r in s["runs"])
    assert {p["name"]: p["state"] for p in s["projects"]} == {"a": "running", "b": "running", "c": "ready"}
    assert core.show("b")["running"]["project"] == "b" and core.show("c")["running"] is None
    assert core.stop_run("b") == "stopped b"
    assert [r["project"] for r in core.runs_now()] == ["a"]
    assert core.stop_run("a") == "stopped a"
    assert core.runs("a")[-1]["parallel"] == ["b"] and core.runs("b")[-1]["parallel"] == ["a"]
    assert "(shared with b)" in cli.format_show(core.show("a"))


def test_legacy_run_counts(home, monkeypatch, machine):
    """An older perchd's run: its machine-wide lock and record count, and its stop file is used."""
    core.state("running.json").write_text(json.dumps({"project": "a", "started": NOW}))
    with open(core.state("run.lock"), "a") as old:
        fcntl.flock(old, fcntl.LOCK_EX)
        assert [r["project"] for r in core.runs_now()] == ["a"]
        assert decision("a")[2] == "already running a"
        assert core.run_project(core.load_config(), ACC, "a") is None
        assert decision()[1] in ("b", "c")
        assert decision(max_parallel_runs=1)[2] == "running: a (max_parallel_runs = 1)"
        machine("b")
        assert decision("c")[2] == "running: a, b (max_parallel_runs = 2)"
        assert core.stop_run("a", wait=0).startswith("asked a to stop")
        assert core.state("stop_request").exists() and not core._run_file("a", ".stop").exists()
    assert [r["project"] for r in core.runs_now()] == ["b"]


@pytest.mark.parametrize("going, seen", [(1, False), (2, True)])
def test_watchdog_checks_sooner_with_two_runs(machine, monkeypatch, going, seen):
    monkeypatch.setattr(core, "PARALLEL_WATCH_S", 0.2)
    monkeypatch.setattr(core, "stop_reason", lambda *a, **k: "cap")
    if going == 2:
        monkeypatch.setattr(core, "stop_reason", lambda *a, **k: None)
        machine("b")
        monkeypatch.setattr(core, "stop_reason", lambda *a, **k: "cap")
    cfg = core.load_config()
    if not seen:
        threading.Timer(1.0, lambda: core._run_file("a", ".stop").write_text("x")).start()
    rec = core.run_project(cfg, ACC, "a")
    assert rec["stopped"] == ("cap" if seen else "stopped by hand")


def test_scheduled_run_must_be_ready(machine):
    cfg = core.load_config()
    cfg["projects"]["a"]["paused"] = True
    accs = {"a@x": {**ACC, "alias": "", "disabled": False}}
    assert core.decide(cfg, accs, core.now(cfg), "a", True)[1] == "a"  # by hand
    assert core.decide(cfg, accs, core.now(cfg), "a", scheduled=True)[2] == "project a is paused"


@pytest.fixture
def ticking(home, monkeypatch):
    """A tick that decides for project "my app"; records the systemd-run call and in-process runs."""
    calls = {"cmd": None, "ran": []}
    cfg = core.load_config()
    cfg["projects"]["my app"] = {**core.PROJECT_DEFAULTS, "path": str(home)}
    core.save_config(cfg)
    monkeypatch.setattr(core, "sample", lambda cfg, force=False: {})
    monkeypatch.setattr(core, "decide", lambda *a, **k: (ACC, "my app", "run my app"))
    monkeypatch.setattr(core, "sync_repo", lambda p: (True, "pulled 1 commit"))
    monkeypatch.setattr(core, "run_project", lambda cfg, acc, name, **k: calls["ran"].append((name, k)))
    monkeypatch.setattr(core.shutil, "which", lambda x: f"/usr/bin/{x}")
    calls["code"] = 0

    def run(cmd, **kw):
        calls["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, calls["code"], "", "no bus")
    monkeypatch.setattr(core.subprocess, "run", run)
    return calls


def test_tick_starts_a_transient_unit(ticking):
    core.tick(detach=True)
    cmd = ticking["cmd"]
    assert cmd[:4] == ["/usr/bin/systemd-run", "--user", "--collect", "--unit"]
    assert cmd[4].startswith("perchd-run-my_app-")
    assert cmd[5].startswith("--setenv=PERCHD_HOME=")
    assert cmd[6:] == [sys.executable, "-m", "perchd", "tick", "--project", "my app", "--scheduled",
                       "--sync", "pulled 1 commit"]
    assert ticking["ran"] == []


@pytest.mark.parametrize("why", ["fails", "missing", "max 1"])
def test_tick_runs_in_process(ticking, monkeypatch, why):
    if why == "fails":
        ticking["code"] = 1
    elif why == "missing":
        monkeypatch.setattr(core.shutil, "which", lambda x: None)
    else:
        cfg = core.load_config()
        cfg["max_parallel_runs"] = 1
        core.save_config(cfg)
    core.tick(detach=True)
    assert ticking["ran"] == [("my app", {"manual": False, "sync": "pulled 1 commit", "note": ""})]
    assert (ticking["cmd"] is None) == (why != "fails")


@pytest.mark.parametrize("argv, want", [
    (["tick"], dict(ignore_window=False, scheduled=False, detach=True)),
    (["tick", "--project", "a"], dict(ignore_window=True, scheduled=False, detach=False)),
    (["tick", "--project", "a", "--scheduled"], dict(ignore_window=False, scheduled=True, detach=False))])
def test_tick_flags(home, monkeypatch, argv, want):
    got = {}
    monkeypatch.setattr(core, "tick", lambda dry, only, **kw: got.update(kw))
    monkeypatch.setattr(sys, "argv", ["perchd", *argv])
    cli.main()
    assert {k: got[k] for k in want} == want


def test_set_validates(home, monkeypatch):
    for bad in ("0", "6", "1.5", "true"):
        monkeypatch.setattr(sys, "argv", ["perchd", "set", "max_parallel_runs", bad])
        with pytest.raises(SystemExit):
            cli.main()
    monkeypatch.setattr(sys, "argv", ["perchd", "set", "max_parallel_runs", "3"])
    cli.main()
    assert core.load_config()["max_parallel_runs"] == 3


def test_older_status_without_runs():
    r = {"project": "app"}
    assert folders.runs_of({"running": r}) == [r] and folders.runs_of({"running": None}) == []
    assert folders.runs_of({"running": r, "runs": [r, {"project": "b"}]})[1]["project"] == "b"
    sp = {"machine": None, "path": "/p/b"}
    st = {"projects": [{"name": "b", "path": "/p/b"}], "running": r, "runs": [r, {"project": "b"}]}
    assert folders.autorun_of(sp, {"local": st}, ["local"]) == {"project": "b"}


@pytest.mark.parametrize("old", [False, True])
def test_hub_lists_runs_and_sets_the_number(home, monkeypatch, old):
    a, b = {"project": "app", "started": NOW}, {"project": "lib", "started": NOW}
    st = core.status("local")
    extra = {"running": a, "runs": [a, b]}
    if old:  # an older perchd: no `runs`, no max_parallel_runs
        extra = {"running": a, "config": {k: v for k, v in st["config"].items() if k != "max_parallel_runs"}}
    fake_hub(home, monkeypatch, [], extra)
    if old:
        base = AutorunApp.call

        async def call(self, host, *args, **kw):
            ok, out = await base(self, host, *args, **kw)
            if args[:1] == ("status",):
                out = json.dumps({k: v for k, v in json.loads(out).items() if k != "runs"})
            return ok, out
        monkeypatch.setattr(AutorunApp, "call", call)
    sent = []
    monkeypatch.setattr(AutorunApp, "send", lambda self, host, *args, **kw: sent.append((host, *args)))

    async def go():
        app = AutorunApp()
        async with app.run_test(size=(160, 40)) as pilot:
            await pilot.pause(0.5)
            head = app.screen.query_one(Overview).render().plain
            app.push_screen(SettingsScreen())
            await pilot.pause(0.3)
            t = app.screen.query_one(DataTable)
            await pilot.press(*"jjjjj", "plus")
            await pilot.pause(1.0)
            return head, [str(c) for c in t.get_row_at(5)]
    head, row = asyncio.run(go())
    if old:
        assert "running app on local for" in head and row[1] == "-" and "perchd deploy local" in row[2] and not sent
    else:
        assert "running app, lib on local" in head and row[1] == "3" and row[2].startswith("2 running now")
        assert sent == [("local", "set", "max_parallel_runs", "3")]
