"""The hub as a Hyprland window: a fake Hyprland request socket and the perchd.sock client and server."""

import asyncio
import json
import os
import shutil
import subprocess
import tempfile

import pytest

from perchd import backend as hc
from perchd import core, window
from perchd.tui import AutorunApp

ADDR = "0xabc"


class FakeHypr:
    """Hyprland's request socket: j/clients, j/activeworkspace, dispatch (recorded, answers ok)."""

    def __init__(self, path, clients, workspace="3"):
        self.path, self.clients, self.workspace = path, clients, workspace
        self.dispatches = []

    async def handle(self, reader, writer):
        msg = (await reader.read(65536)).decode()
        if msg == "j/clients":
            out = json.dumps(self.clients)
        elif msg == "j/activeworkspace":
            out = json.dumps({"id": int(self.workspace), "name": self.workspace})
        elif msg.startswith("dispatch "):
            self.dispatches.append(msg[len("dispatch "):])
            out = "ok"
        else:
            out = "unknown request"
        writer.write(out.encode())
        await writer.drain()
        writer.close()

    async def start(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.server = await asyncio.start_unix_server(self.handle, self.path)
        return self


@pytest.fixture
def run_dir(monkeypatch):
    """XDG_RUNTIME_DIR and HYPRLAND_INSTANCE_SIGNATURE in a short /tmp dir (unix socket paths are short)."""
    d = tempfile.mkdtemp(prefix="pw", dir="/tmp")
    monkeypatch.setenv("XDG_RUNTIME_DIR", d)
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "sig")
    yield d
    shutil.rmtree(d, ignore_errors=True)


def hypr_path(d):
    return os.path.join(d, "hypr", "sig", ".socket.sock")


def own_client():
    """A perchd window whose pid is an ancestor of this process, as foot is of the hub."""
    return {"class": "perchd", "title": "perchd", "pid": os.getppid(), "address": ADDR}


def test_show_moves_to_the_active_workspace_and_focuses(run_dir):
    async def go():
        fake = await FakeHypr(hypr_path(run_dir), [{"class": "foot", "pid": 1, "address": "0x1"}, own_client()]).start()
        w = window.Window()
        assert await w.find(tries=1) == ADDR
        await w.show()
        return fake.dispatches
    assert asyncio.run(go()) == [
        f'hl.dsp.window.move({{ workspace = "3", follow = false, window = "address:{ADDR}" }})',
        f'hl.dsp.focus({{ window = "address:{ADDR}" }})']


def test_hide_parks_in_special_perchd(run_dir):
    async def go():
        fake = await FakeHypr(hypr_path(run_dir), [own_client()]).start()
        w = window.Window()
        await w.find(tries=1)
        await w.park()
        return fake.dispatches
    assert asyncio.run(go()) == [
        f'hl.dsp.window.move({{ workspace = "special:perchd", follow = false, window = "address:{ADDR}" }})']


def test_a_perchd_window_of_another_process_is_not_ours(run_dir):
    async def go():
        await FakeHypr(hypr_path(run_dir), [{**own_client(), "pid": 999999}]).start()
        return await window.Window().find(tries=2, wait=0.01)
    assert asyncio.run(go()) is None


def test_without_hyprland_no_window_is_looked_for(run_dir, monkeypatch):
    monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE")
    assert asyncio.run(window.Window().find()) is None


def test_show_client_pokes_a_running_hub(run_dir, monkeypatch):
    got = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: got.append(("spawn", a)))

    async def go():
        async def on_cmd(cmd):
            got.append(cmd)
            return "ok"
        server = await window.serve(on_cmd)
        assert oct(os.stat(window.sock_path()).st_mode & 0o777) == "0o600"
        assert await asyncio.to_thread(window.client, "show") == 0
        assert await asyncio.to_thread(window.client, "start") == 0  # runs already: nothing to start
        server.close()
    asyncio.run(go())
    assert got == ["show"]


@pytest.mark.parametrize("cmd,park", [("show", False), ("start", True)])
def test_without_a_hub_foot_is_spawned(run_dir, monkeypatch, cmd, park):
    got = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: got.append((argv, kw)))
    monkeypatch.setattr(window.sys, "argv", ["/usr/bin/perchd"])
    monkeypatch.setattr(window.os, "access", lambda p, m: True)
    assert window.client(cmd) == 0
    argv, kw = got[0]
    assert argv == ["foot", "--app-id=perchd", "--title=perchd", "-e", "/usr/bin/perchd", "--window",
                    *(["--park"] if park else [])]
    assert kw["start_new_session"] is True


def test_window_hub_shows_on_poke_and_parks_on_q(home, run_dir, monkeypatch):
    """The hub serves perchd.sock: `show` brings the window over and focuses it; q parks it and resets."""
    async def snapshot(self):
        return {"doc": None, "apps": {}, "terminals": []}
    monkeypatch.setattr(hc.HcBackend, "snapshot", snapshot)
    (home.parent / "perchd/config/hosts.toml").write_text('hosts = ["local"]\n')
    status = core.status("local")

    async def call(self, host, *args, **kw):
        if args[:1] == ("status",):
            return True, json.dumps(status)
        return False, "not faked"
    monkeypatch.setattr(AutorunApp, "call", call)
    exits = []
    monkeypatch.setattr(AutorunApp, "exit_now", lambda self: exits.append(1))

    async def go():
        fake = await FakeHypr(hypr_path(run_dir), [own_client()]).start()
        app = AutorunApp(window=True, park=True)
        assert app.resident and app.popup and not app.backend.defer_focus
        async with app.run_test(size=(160, 40)) as pilot:
            for _ in range(20):
                await pilot.pause(0.05)
                if app.hidden:
                    break
            parked = list(fake.dispatches)
            assert app.hidden
            assert await asyncio.to_thread(window.poke, "show") == "ok"
            shown = list(fake.dispatches[len(parked):])
            assert not app.hidden
            await pilot.press("q")
            for _ in range(20):
                await pilot.pause(0.05)
                if app.hidden:
                    break
            hidden = fake.dispatches[len(parked) + len(shown):]
            assert app.hidden
            assert await asyncio.to_thread(window.poke, "stop") == "ok"
            await pilot.pause(0.1)
            app.win_server.close()
        fake.server.close()
        await fake.server.wait_closed()
        return parked, shown, hidden
    parked, shown, hidden = asyncio.run(go())
    park = f'hl.dsp.window.move({{ workspace = "special:perchd", follow = false, window = "address:{ADDR}" }})'
    assert parked == [park] and hidden == [park]
    assert shown[0].startswith('hl.dsp.window.move({ workspace = "3"') and shown[1].startswith("hl.dsp.focus(")
    assert exits == [1]  # stop


def test_cli_second_window_hub_and_stop_poke_the_running_one(run_dir, monkeypatch, capsys):
    """`perchd --window` while one runs only shows it; `perchd stop` stops it (hc left out here)."""
    from perchd import cli
    got = []
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    monkeypatch.setattr(cli.core, "migrate_home", lambda: [])

    async def go():
        async def on_cmd(cmd):
            got.append(cmd)
            return "ok"
        server = await window.serve(on_cmd)
        for argv in (["perchd", "--window"], ["perchd", "tui", "--window"], ["perchd", "stop"]):
            monkeypatch.setattr(cli.sys, "argv", argv)
            await asyncio.to_thread(cli.main)
        server.close()
    asyncio.run(go())
    assert got == ["show", "show", "stop"]
    assert "stopped the window hub" in capsys.readouterr().out
