"""run_activity: the subagents and last tool call of a run, from fake transcripts."""

import json

from perchd import core

SID = "0000003c-1c2d-4e5f-8a9b-00000000003c"
AT = "2026-01-01T10:00:00.000Z"


def rec(kind, content, stop=None, **extra):
    return {"type": kind, "timestamp": AT, "message": {"role": kind, "content": content, "stop_reason": stop}, **extra}


def tool(name, **args):
    return rec("assistant", [{"type": "tool_use", "id": "t", "name": name, "input": args}], "tool_use", cwd="/p/app")


def write(path, *records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in records))


def agent(proj, name, desc, *records):
    d = proj / SID / "subagents"
    write(d / f"agent-{name}.jsonl", *records)
    (d / f"agent-{name}.meta.json").write_text(json.dumps({"description": desc, "model": "claude-sonnet-5-5"}))


def test_running_done_and_main(home):
    proj = home / ".claude/projects/-p-app"
    write(proj / f"{SID}.jsonl", tool("Bash", command="pytest  -q\n"), {"type": "data-flow-records"})
    agent(proj, "a", "reading", tool("Read", file_path="/p/app/results/a.json"),
          rec("user", [{"type": "tool_result", "content": "x" * 100_000}]))
    agent(proj, "b", "finished", rec("assistant", [{"type": "text", "text": "ok"}], "end_turn"))
    agent(proj, "c", "calling", tool("Bash", command="ls"), "{cut")
    act = core.run_activity(SID)
    assert act["main"] == {"tool": "Bash", "detail": "pytest -q", "at": AT}
    got = {a["desc"]: a for a in act["agents"]}
    assert {k: a["state"] for k, a in got.items()} == {"reading": "running", "finished": "done", "calling": "running"}
    assert got["calling"]["detail"] == "ls" and got["calling"]["model"] == "claude-sonnet-5-5"
    # the 100 KB result fills the first tail: a longer one finds the tool call
    assert got["reading"]["detail"] == "results/a.json"


def test_missing_and_garbled(home):
    empty = {"agents": [], "main": {}}
    assert core.run_activity(SID) == empty
    proj = home / ".claude/projects/-p-app"
    write(proj / f"{SID}.jsonl", "not json", "[1]", '{"type": "assistant", "message": 3}')
    agent(proj, "a", "garbled", "\x00\x01")
    write(proj / SID / "subagents/agent-nometa.jsonl", tool("Bash", command="ls"))
    assert core.run_activity(SID) == empty
