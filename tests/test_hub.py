"""Hub: the flags of opened sessions."""

import json

from perchd import core
from perchd.tui import AutorunApp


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
