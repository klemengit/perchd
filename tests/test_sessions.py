"""Sessions started in a subfolder belong to the project of their git root, as in `recent()`."""

import time

from conftest import claude_transcript
from perchd import sessions


def make_project(home, name):
    proj = home / "Work" / name
    (proj / ".git").mkdir(parents=True)
    (proj / ".claude").mkdir()
    return proj


def ids(path):
    return sorted(f.stem for f, _ in sessions.files(path))


def test_subfolder_session_listed_on_project(home):
    proj = make_project(home, "proj")
    now = time.time()
    claude_transcript(home, str(proj), "root", mtime=now)
    claude_transcript(home, str(proj / ".claude"), "sub", mtime=now)
    assert ids(proj) == ["root", "sub"]
    assert sorted(s["id"] for s in sessions.list_sessions(str(proj))) == ["root", "sub"]
    assert [r["path"] for r in sessions.recent(14)] == [str(proj)]
    assert sessions.recent(14)[0]["sessions"] == 2


def test_sibling_with_same_prefix_not_listed(home):
    proj = make_project(home, "proj")
    old = make_project(home, "proj-old")
    claude_transcript(home, str(proj), "mine")
    claude_transcript(home, str(old), "theirs")
    claude_transcript(home, str(old / ".claude"), "theirs-sub")
    assert ids(proj) == ["mine"]
    assert ids(old) == ["theirs", "theirs-sub"]


def test_nested_repo_not_pulled_in(home):
    proj = make_project(home, "proj")
    (proj / "src").mkdir()
    inner = proj / "vendor" / "lib"
    (inner / ".git").mkdir(parents=True)
    claude_transcript(home, str(proj), "mine")
    claude_transcript(home, str(proj / "src"), "src-sub")
    claude_transcript(home, str(inner), "inner")
    assert ids(proj) == ["mine", "src-sub"]
    assert ids(inner) == ["inner"]


def test_subfolder_in_cswap_profile_keeps_account(home):
    proj = make_project(home, "proj")
    prof = home / ".local/share/claude-swap/sessions/2-me@example.com/projects"
    d = prof / sessions.encode(proj / ".claude")
    d.mkdir(parents=True)
    src = claude_transcript(home, str(proj / ".claude"), "sub")
    (d / "sub.jsonl").write_bytes(src.read_bytes())
    src.unlink()
    src.parent.rmdir()
    assert [(f.stem, a) for f, a in sessions.files(proj)] == [("sub", "2")]
