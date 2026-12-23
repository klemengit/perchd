"""Handoff: pack/unpack, project-info, and the hub's plan and send with a fake `call`."""

import asyncio
import io
import json
import subprocess
import tarfile

import pytest

from perchd import backend as hc
from perchd import core, handoff
from perchd.tui import AutorunApp


def run(cmd, cwd):
    subprocess.run(cmd, cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin", "HOME": str(cwd)})


def repo(path, *subjects):
    path.mkdir(parents=True, exist_ok=True)
    run(["git", "init", "-q", "-b", "main"], path)
    for i, s in enumerate(subjects):
        (path / f"f{i}.txt").write_text(s)
        run(["git", "add", "."], path)
        run(["git", "commit", "-qm", s], path)
    return path


def test_pack_unpack_round_trip_and_exclusions(tmp_path):
    src = tmp_path / "src"
    for rel in ["a.py", "sub/b.py", ".venv/lib/x.py", "node_modules/m/i.js", "sub/__pycache__/c.pyc", ".env",
                ".env.local", "k.pem", "sub/id.key", "big/data.bin", "keep.txt"]:
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(rel)
    (src / ".handoff-exclude").write_text("# comment\nbig\n*.bin\n")
    (src / "sub/run.sh").write_text("#!/bin/sh\n")
    (src / "sub/run.sh").chmod(0o755)
    (src / "link").symlink_to("a.py")
    buf = io.BytesIO()
    handoff.pack(src, buf)
    dst = tmp_path / "dst"
    dst.mkdir()
    (dst / "old.txt").write_text("stays")
    (dst / "a.py").write_text("overwritten")
    buf.seek(0)
    handoff.unpack(dst, buf)
    got = {str(p.relative_to(dst)) for p in dst.rglob("*") if p.is_file() or p.is_symlink()}
    assert got == {"a.py", "sub/b.py", "keep.txt", ".handoff-exclude", "sub/run.sh", "link", "old.txt"}
    assert (dst / "a.py").read_text() == "a.py" and (dst / "old.txt").read_text() == "stays"
    assert (dst / "sub/run.sh").stat().st_mode & 0o111 and (dst / "link").is_symlink()


def test_unpack_refuses_unsafe_members(tmp_path):
    def archive(name, **kw):
        b = io.BytesIO()
        with tarfile.open(fileobj=b, mode="w:gz") as t:
            ti = tarfile.TarInfo(name)
            for k, v in kw.items():
                setattr(ti, k, v)
            t.addfile(ti, io.BytesIO(b"x") if not kw else None)
        return io.BytesIO(b.getvalue())
    for name in ["../evil.txt", "a/../../evil.txt", "/tmp/evil.txt"]:
        with pytest.raises(ValueError):
            handoff.unpack(tmp_path / "d", archive(name))
    assert not (tmp_path / "evil.txt").exists()
    b = io.BytesIO()  # a file written through a symlink that points outside
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        ln = tarfile.TarInfo("out")
        ln.type, ln.linkname = tarfile.SYMTYPE, str(tmp_path / "outside")
        t.addfile(ln)
        t.addfile(tarfile.TarInfo("out/evil.txt"), io.BytesIO())
    (tmp_path / "outside").mkdir()
    with pytest.raises(ValueError):
        handoff.unpack(tmp_path / "d2", io.BytesIO(b.getvalue()))
    assert not list((tmp_path / "outside").iterdir())


def test_info_ancestry_and_dirty(tmp_path):
    a = repo(tmp_path / "a", "one", "two", "three")
    old = handoff.info(a)["head"]
    run(["git", "reset", "-q", "--hard", "HEAD~2"], a)
    base = handoff.info(a)["head"]
    run(["git", "reset", "-q", "--hard", old], a)
    i = handoff.info(a, base)
    assert i["base_is_ancestor"] and i["behind"] == 2 and i["git"] and i["dirty"] == []
    b = repo(tmp_path / "b", "other")
    j = handoff.info(a, handoff.info(b)["head"])  # a commit a never had
    assert j["base_known"] is False and j["base_is_ancestor"] is False
    (a / "new.txt").write_text("x")
    (a / "pyproject.toml").write_text("")
    k = handoff.info(a)
    assert k["dirty"] == ["new.txt", "pyproject.toml"] and k["pyproject"] and k["size"] > 0
    assert handoff.info(tmp_path / "nope")["exists"] is False


class Fake:
    """`call` for two machines on one disk: `local` has home tmp/h1, `box` has tmp/h2."""

    def __init__(self, tmp):
        self.homes = {"local": tmp / "h1", "box": tmp / "h2"}
        for h in self.homes.values():
            h.mkdir()
        self.log, self.imports = [], []

    def real(self, host, p):
        return p.replace("~", str(self.homes[host]), 1) if p.startswith("~") else p

    async def __call__(self, host, *args, timeout=15, stdin=None, raw=False):
        self.log.append((host, args[0]))
        a = list(args)
        if a[0] == "status":
            return True, json.dumps(core.status("local"))
        if a[0] == "project-info":
            i = handoff.info(self.real(host, a[1]), a[a.index("--base") + 1] if "--base" in a else None)
            i["home"] = str(self.homes[host])
            return True, json.dumps(i)
        if a[0] == "pack-project":
            b = io.BytesIO()
            handoff.pack(self.real(host, a[1]), b)
            return True, b.getvalue()
        if a[0] == "unpack-project":
            return True, json.dumps({"files": handoff.unpack(self.real(host, a[1]), io.BytesIO(stdin))})
        if a[0] == "sessions" and "--recent" in a:
            return True, "[]"
        if a[0] == "sessions":
            return True, json.dumps([{"id": "s1", "last_activity": "2026-01-01T00:00:00"},
                                     {"id": "s2", "last_activity": "2026-02-01T00:00:00"},
                                     {"id": "g1", "harness": "agy", "last_activity": "2026-03-01T00:00:00"}])
        if a[0] == "export-session":
            return True, json.dumps({"id": a[1]})
        if a[0] == "import-session":
            self.imports.append((host, a[1], json.loads(stdin)["id"]))
            return True, json.dumps({"status": "same" if json.loads(stdin)["id"] == "s1" else "written"})
        return False, "not faked"


@pytest.fixture
def hub(tmp_path, home, monkeypatch):
    fake = Fake(tmp_path)
    monkeypatch.setattr(AutorunApp, "call", lambda self, *a, **k: fake(*a, **k))
    (home.parent / "perchd/config/hosts.toml").write_text('hosts = ["local", "box"]\n')
    app = AutorunApp()
    app.save_mem = lambda: None
    app.action_refresh = lambda: None
    proj = repo(fake.homes["local"] / "projects/app", "one", "two")
    (proj / "pyproject.toml").write_text("")
    run(["git", "add", "."], proj)
    run(["git", "commit", "-qm", "pyproject"], proj)
    (proj / ".venv").mkdir()
    (proj / ".venv/junk").write_text("x")
    (proj / ".gitignore").write_text(".venv\n")
    run(["git", "add", "."], proj)
    run(["git", "commit", "-qm", "ignore"], proj)
    key = app.entry(None, str(proj))["key"]
    return app, fake, key, proj


def test_plan_new_folder_and_happy_path(hub):
    app, fake, key, proj = hub
    plan = asyncio.run(app.handoff_plan(key, "box"))
    assert plan["stop"] == [] and plan["new"] and plan["tpath"] == "~/projects/app"
    assert plan["sessions"] == ["s2", "s1"] and plan["size"] > 0 and plan["pyproject"]
    seen = []
    res = asyncio.run(app.handoff_send(plan, seen.append))
    target = fake.homes["box"] / "projects/app"
    assert (target / "pyproject.toml").exists() and not (target / ".venv").exists() and (target / ".git").is_dir()
    assert res["resume"] == "s2" and res["pyproject"] and res["key"] == f"box:{target}"
    assert fake.imports == [("box", str(target), "s2"), ("box", str(target), "s1")]  # no agy
    assert app.mem["folders"][res["key"]]["machine"] == "box"
    assert any("already there" in t for t, _ in seen[-1]) and key in app.mem["folders"]
    assert not any(c in ("retire-session",) for _, c in fake.log)
    # second time: the copy there is the same commit and clean, so it may go on ("older copy", 0 behind)
    again = asyncio.run(app.handoff_plan(key, "box"))
    assert again["stop"] == [] and not again["new"] and again["behind"] == 0


def test_plan_stops_when_target_has_other_commits_or_changes(hub):
    app, fake, key, proj = hub
    asyncio.run(app.handoff_send(asyncio.run(app.handoff_plan(key, "box")), lambda x: None))
    target = fake.homes["box"] / "projects/app"
    (target / "extra.txt").write_text("e")
    run(["git", "add", "."], target)
    run(["git", "commit", "-qm", "made on box"], target)
    plan = asyncio.run(app.handoff_plan(key, "box"))
    assert plan["stop"][0] == "box has commits this copy lacks"
    assert "made on box" in plan["stop"][1] and "T on box's row" in plan["stop"][-1]
    run(["git", "reset", "-q", "--hard", "HEAD~1"], target)
    (target / "wip.txt").write_text("w")
    plan = asyncio.run(app.handoff_plan(key, "box"))
    assert plan["stop"] == ["box has uncommitted changes that differ from this copy", "  wip.txt"]


def test_plan_stops_for_a_non_git_folder_that_exists(hub):
    app, fake, key, proj = hub
    other = fake.homes["local"] / "plain"
    other.mkdir()
    (other / "a.txt").write_text("a")
    k2 = app.entry(None, str(other))["key"]
    assert asyncio.run(app.handoff_plan(k2, "box"))["new"]  # absent there: goes
    t = fake.homes["box"] / "plain"
    t.mkdir()
    (t / "b.txt").write_text("b")
    plan = asyncio.run(app.handoff_plan(k2, "box"))
    assert plan["stop"] and "already has files" in plan["stop"][0]


def test_screen_pick_plan_send(hub, home, monkeypatch):
    app, fake, key, proj = hub

    async def snapshot(self):
        return {"doc": None, "apps": {}, "terminals": []}
    monkeypatch.setattr(hc.HcBackend, "snapshot", snapshot)
    from perchd.tui import HandoffScreen
    del app.action_refresh, app.save_mem  # the real ones: the app runs here

    async def go():
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause(0.5)
            app.push_screen(HandoffScreen(key))
            await pilot.pause(0.3)
            scr = app.screen
            assert isinstance(scr, HandoffScreen) and scr.letters == {"b": "box"}
            await pilot.press("b")
            for _ in range(60):
                await pilot.pause(0.1)
                if scr.plan:
                    break
            assert scr.plan and not scr.plan["stop"]
            await pilot.press("enter")
            for _ in range(40):
                await pilot.pause(0.1)
                if scr.phase == "done":
                    break
            assert scr.phase == "done" and scr.result["resume"] == "s2"
    asyncio.run(go())


def test_identical_leftovers_do_not_stop_a_send(hub):
    app, fake, key, proj = hub
    (proj / "wip.txt").write_text("same")
    (proj / "sub").mkdir()
    (proj / "sub/new.py").write_text("x")
    asyncio.run(app.handoff_send(asyncio.run(app.handoff_plan(key, "box")), lambda x: None))
    plan = asyncio.run(app.handoff_plan(key, "box"))  # the copy there has the same untracked files
    assert plan["stop"] == []
    target = fake.homes["box"] / "projects/app"
    for n in range(4):
        (target / f"d{n}.txt").write_text("other")
    (target / "wip.txt").write_text("changed there")
    stop = asyncio.run(app.handoff_plan(key, "box"))["stop"]
    assert stop[0].startswith("box has uncommitted changes") and len(stop) == 4
    assert all(x.startswith("  ") for x in stop[1:])


def test_import_session_replaces_only_an_extended_copy(home, tmp_path):
    import base64
    from perchd import sessions
    proj = tmp_path / "proj"
    proj.mkdir()

    def pkg(text):
        return {"id": "sid", "root": "/src/proj", "files": {"sid.jsonl": base64.b64encode(text.encode()).decode()}}
    l1, l2, l3 = ('{"cwd":"/src/proj","n":%d}\n' % i for i in (1, 2, 3))
    f = lambda: next(iter(sessions.find_transcript("sid")))
    assert sessions.import_session(str(proj), pkg(l1))["status"] == "written"
    with pytest.raises(ValueError):  # without the flag an existing session is an error
        sessions.import_session(str(proj), pkg(l1))
    assert sessions.import_session(str(proj), pkg(l1 + l2), True)["status"] == "replaced"
    assert f().read_text().count("\n") == 2 and str(proj) in f().read_text()
    assert sessions.import_session(str(proj), pkg(l1 + l2), True)["status"] == "same"
    assert sessions.import_session(str(proj), pkg(l1), True)["status"] == "newer-here"
    assert f().read_text().count("\n") == 2
    assert sessions.import_session(str(proj), pkg(l1 + l3), True)["status"] == "both-changed"
    assert f().read_text().count("\n") == 2 and not list(f().parent.glob("*.new"))


def test_send_reports_sessions_changed_on_both_sides(hub, monkeypatch):
    app, fake, key, proj = hub
    plan = asyncio.run(app.handoff_plan(key, "box"))
    real = fake.__call__

    async def call(host, *a, **k):
        if a[0] == "import-session":
            return True, json.dumps({"status": "both-changed"})
        return await real(host, *a, **k)
    monkeypatch.setattr(AutorunApp, "call", lambda self, *a, **k: call(*a, **k))
    seen = []
    asyncio.run(app.handoff_send(plan, seen.append))
    assert "2 changed on both sides, kept" in seen[-1][-1][0]
