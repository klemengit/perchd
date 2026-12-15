"""Live agent rows from hc terminals: harness and session id."""

from perchd.backend import agent_of, folders_of


def term(addr="t1", app="claude-code", argv=("claude",), pid=100, labels=None, msg=None, state="working"):
    return {"address": addr, "state": "live", "cwd": "/p", "argv": ["bash"],
            "foreground": {"argv": list(argv), "pid": pid, "cwd": "/p", "name": argv[0].rsplit("/", 1)[-1]},
            "status": {"app": app, "state": state, **({"msg": msg} if msg else {})}, "labels": labels or {},
            "title": "user@host: ~/p"}


def test_claude_from_sessions_file_beats_stale_argv():
    t = term(argv=("/usr/lib/claude-code/claude", "--resume", "OLD"), pid=359756)
    ids = {"359756": {"harness": "claude", "session_id": "NOW"}}
    a = agent_of(t, ids)
    assert a["harness"] == "claude" and a["session_id"] == "NOW"


def test_bare_claude():
    t = term(argv=("claude", "--dangerously-skip-permissions"), pid=7)
    assert agent_of(t, {"7": {"harness": "claude", "session_id": "S"}})["session_id"] == "S"
    assert agent_of(t, {})["session_id"] is None  # nothing names it
    assert agent_of(t)["session_id"] is None


def test_argv_only_without_map():
    t = term(argv=("claude", "--resume", "R"), pid=7)
    assert agent_of(t)["session_id"] == "R"           # an older perchd there: no map
    assert agent_of(t, {})["session_id"] is None      # a map without this process: argv may be stale


def test_cswap_child():
    t = term(argv=("cswap", "run", "2", "--share-history", "--", "--resume", "OLD"), pid=50)
    ids = {"51": {"harness": "claude", "session_id": "NOW", "ppids": ["50", "40"]},
           "61": {"harness": "claude", "session_id": "OTHER", "ppids": ["60", "40"]}}
    assert agent_of(t, ids)["session_id"] == "NOW"    # claude is cswap's child; not the stale argv id
    shell = term(argv=("bash",), pid=40)
    assert agent_of(shell, ids)["session_id"] is None  # two sessions below it: no guess


def test_agy():
    t = term(app="antigravity", argv=("agy", "--dangerously-skip-permissions"), pid=9, msg="Fix the parser")
    a = agent_of(t, {"9": {"harness": "agy", "session_id": "G1"}})
    assert a["harness"] == "agy" and a["session_id"] == "G1" and a["msg"] == "Fix the parser"
    t2 = term(app="antigravity", argv=("agy", "--conversation", "G2"), pid=10)
    assert agent_of(t2)["session_id"] == "G2" and agent_of(t2, {})["session_id"] is None


def test_harness_from_argv_and_unknown_app():
    assert agent_of(term(app="", argv=("agy",))) is None  # no status: not an agent
    assert agent_of(term(app="codex", argv=("codex",)))["harness"] == "codex"
    assert agent_of(term(app="something", argv=("/home/u/.local/bin/agy",)))["harness"] == "agy"


def test_label_still_read():
    t = term(labels={"claude.session": "L"})
    assert agent_of(t, {})["session_id"] == "L"


def test_folders_of_passes_machine_map():
    snap = {"terminals": [term("t1", pid=1), term("lab/t2", pid=1)]}
    maps = {None: {"1": {"harness": "claude", "session_id": "LOCAL"}},
            "lab": {"1": {"harness": "claude", "session_id": "REMOTE"}}}
    fs = folders_of(snap, lambda m, c: c, maps.get)
    got = {f["machine"]: f["agents"][0]["session_id"] for f in fs}
    assert got == {None: "LOCAL", "lab": "REMOTE"}
