"""One switch: `marked` says if the timer may run a project; the old `enabled` is folded into it."""

import sys

import pytest

from perchd import cli, core


def write(home, body):
    (home.parent / "perchd/config/config.toml").write_text('timezone = "UTC"\n' + body)


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["perchd", *args])
    cli.main()


def flags(name="app"):
    p = core.load_config()["projects"][name]
    return p["marked"], p["enabled"]


@pytest.mark.parametrize("marked, enabled, want", [
    (True, False, False), (True, True, True), (False, True, False), (False, False, False)])
def test_migration_folds_enabled_into_marked(home, marked, enabled, want):
    write(home, f'[projects.app]\npath = "/p"\nmarked = {str(marked).lower()}\nenabled = {str(enabled).lower()}\n')
    assert flags() == (want, True)
    core.save_config(core.load_config())
    core.save_config(core.load_config())
    assert flags() == (want, True)


def test_add_and_set_switch_marked(home, monkeypatch):
    run(monkeypatch, "add", "app", str(home), "--autorun", "off")
    assert flags() == (False, True)
    run(monkeypatch, "add", "app", str(home))  # no flag: the switch stays
    assert flags() == (False, True)
    run(monkeypatch, "add", "app", str(home), "--autorun", "on")
    assert flags() == (True, True)
    run(monkeypatch, "set", "project", "app", "enabled", "false")  # an older hub
    assert flags() == (False, True)
    run(monkeypatch, "set", "project", "app", "enabled", "true")
    assert flags() == (True, True)


def test_timer_skips_unmarked_but_run_now_takes_it(home):
    write(home, f'start_time = "00:00"\nend_time = "00:00"\n[projects.app]\npath = "{home}"\nmarked = false\n')
    cfg = core.load_config()
    accs = {"a@x": {"email": "a@x", "number": "1", "d7": 1.0, "h5": 1.0, "d7_reset": None,
                    "alias": "", "disabled": False}}
    t = core.now(cfg)
    assert core.project_state(cfg["projects"]["app"]) == "off"
    assert core.decide(cfg, accs, t)[1:] == (None, "no ready project")
    assert core.decide(cfg, accs, t, "app", scheduled=True)[1:] == (None, "project app is off")
    assert core.decide(cfg, accs, t, "app")[1] == "app"
