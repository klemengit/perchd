"""hop's rows and key assignment."""

import json

import pytest

from perchd import hopd as hop


@pytest.fixture(autouse=True)
def keys_file(tmp_path, monkeypatch):
    """Never the real ~/.local/state/hop."""
    path = tmp_path / "keys.json"
    monkeypatch.setattr(hop, "KEYS", str(path))
    monkeypatch.setattr(hop, "SEEN", str(tmp_path / "keys-seen.json"))
    return path


def test_forget_keys_drops_keys_unused_for_30_days():
    saved = {"/a": "a", "/b": "b", "/c": "c"}
    seen = {"/a": "2026-11-01", "/b": "2026-12-20"}
    assert hop.forget_keys(saved, seen, {"/b"}, "2026-12-24")
    assert saved == {"/b": "b", "/c": "c"}  # /a gone; /c had no day, so it starts today
    assert seen == {"/b": "2026-12-24", "/c": "2026-12-24"}
    assert not hop.forget_keys(saved, seen, {"/b"}, "2026-12-24")  # nothing new: no write


def test_forget_keys_keeps_an_open_project_however_old():
    saved, seen = {"/a": "a"}, {"/a": "2026-01-01"}
    hop.forget_keys(saved, seen, {"/a"}, "2026-12-24")
    assert saved == {"/a": "a"} and seen["/a"] == "2026-12-24"


def row(path, machine=None):
    return {"label": path.rsplit("/", 1)[-1], "machine": machine, "path": path}


def keys(local, remote=()):
    items = [{"label": n, "machine": None} for n in local] + [{"label": n, "machine": "box"} for n in remote]
    hop.assign_keys(items, {})
    return [it["jump"] for it in items]


def check_prefix_free(got):
    for i, a in enumerate(got):
        assert a and not any(b.startswith(a) for j, b in enumerate(got) if j != i), got


def test_keys_from_names():
    got = keys(["just-os", "just-mail", "garden-planner", "sdk", "solar-report", "just-doc", "just-chat",
                "home-server"], ["just-mail", "server"])
    assert got == ["o", "m", "g", "s", "a", "d", "t", "e", "M", "R"], got
    check_prefix_free(got)


def test_keys_clashes():
    """Identical names, a code that starts another one, and names without usable letters."""
    got = keys(["mail", "mail", "os", "osa", "~", "hq"], ["mail"])
    check_prefix_free(got)
    assert got[-1] == "M" and got[4:6] == ["a", "d"], got
    assert got == keys(["mail", "mail", "os", "osa", "~", "hq"], ["mail"])  # deterministic


def term(n, tab, state, space="s1"):
    return {"address": f"t{n}", "created_ms": n, "cwd": "/p/just-os", "status": {"state": state},
            "title": "zzz", "labels": {"herdr.space": space, "herdr.tab": tab}}


def test_space_with_tabs_is_one_row():
    """Keyed by its name, most urgent state, last active tab."""
    terms = [term(1, "a", "idle"), term(2, "b", "blocked"), term(3, "c", "working")]
    skey = hop.layout_key(None, hop.identity("space", "s1"))
    third = hop.layout_key(None, hop.tab_local_of(terms[2]))
    _, items = hop.build(terms, {"active": {skey: third}})
    hop.assign_keys(items, {})
    (it,) = items
    assert (it["name"], it["jump"], it["state"], it["desc"]) == ("just-os", "o", "waiting",
                                                                 "needs you"), it
    assert len(it["tabs"]) == 3 and it["active"] == 2 and it["members"] == ["t1", "t2", "t3"], it
    assert hop.tab_strip(it, 20)[1] == "1· 2◐ 3●" and hop.tab_strip(it, 6)[1] == "1· …"


def test_finished_is_unseen_until_looked_at():
    def t(state, turn, seen=None):
        labels = {} if seen is None else {"herdr.seen": seen}
        return {"status": {"state": state}, "turn": turn, "labels": labels}
    for state in ("done", "idle"):
        assert hop.term_state(t(state, 3, "2")) == "unseen"
        assert hop.term_state(t(state, 3)) == "unseen"  # never looked at
        assert hop.term_state(t(state, 3, "3")) == state
        assert hop.term_state(t(state, 0)) == state
    assert hop.term_state(t("working", 3)) == "working"
    assert hop.term_state(t("blocked", 3)) == "waiting"


def test_unseen_ranks_between_working_and_done():
    order = ["waiting", "error", "working", "unseen", "done", "idle"]
    assert sorted(hop.RANK, key=hop.RANK.get, reverse=True) == order
    terms = [term(1, "a", "done"), term(2, "b", "done")]
    terms[0].update(turn=2, labels={**terms[0]["labels"], "herdr.seen": "2"})
    terms[1]["turn"] = 1
    h = hop.Hop()
    h.terms = terms
    h.spaces, h.items = hop.build(terms, {})
    hop.assign_keys(h.items, h.keys)
    assert h.items[0]["state"] == "unseen" and [x["state"] for x in h.items[0]["tabs"]] == ["done", "unseen"]
    assert json.loads(h.bar_line())["class"] == "unseen"


def test_hop_is_started_through_perchd(monkeypatch, tmp_path):
    from perchd import hop as client
    script = tmp_path / "perchd"
    script.touch(mode=0o755)
    monkeypatch.setattr(client.sys, "argv", [str(script), "hop", "start"])
    assert client.self_argv() == [str(script), "hop"]
    monkeypatch.setattr(client.sys, "argv", ["/x/perchd/__main__.py", "hop", "start"])
    assert client.self_argv() == [client.sys.executable, "-m", "perchd", "hop"]


# ---------------------------------------------------------------- the closed section (c)
def ago_iso(days):
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def sample_state():
    """tui_cache.json and hub.json as the hub writes them: four folders here, two on box."""
    def f(machine, path, days, **kw):
        key = f"{machine or 'local'}:{path}"
        return key, {"key": key, "machine": machine, "path": path, "name": path.rsplit("/", 1)[-1],
                     "last_activity": ago_iso(days), **kw}
    mem = {"folders": dict([f(None, "/p/just-os", 1), f(None, "/p/garden", 3), f(None, "/p/sdk", 0.1),
                            f(None, "/p/old", 40), f(None, "/p/inbox/q", 0.2), f(None, "/p/gone", 2, forgotten=ago_iso(1)),
                            f("box", "/srv/mail", 2), f("box", "/srv/web", 5)])}
    cache = {"status": {"local": {"projects": []}, "box": {"projects": []}}, "summ": {},
             "folders": {"local:/p/just-os": {"machine": None, "path": "/p/just-os", "agents": [], "spaces": {}}},
             "inbox": {"local": {"folders": ["/p/inbox"], "sessions": []}}}
    return cache, mem


def test_closed_section_from_the_hub_cache():
    """Not live in hop (a terminal's cwd inside it), not old, forgotten or inbox; local first, newest first."""
    cache, mem = sample_state()
    terms = [term(1, "a", "idle", space="s1")]  # cwd /p/just-os
    terms[0]["cwd"] = "/p/just-os/src"
    _, live = hop.build(terms, {})
    saved = {}
    hop.assign_keys(live, saved)
    rows = hop.closed_items(cache, mem, terms, live, saved)
    assert [(r["machine"], r["name"]) for r in rows] == [(None, "sdk"), (None, "garden"), ("box", "mail"), ("box", "web")]
    keys_ = [it["jump"] for it in live] + [r["jump"] for r in rows]
    check_prefix_free(keys_)
    assert not any("c" in k.lower() for k in keys_), keys_
    assert rows[2]["jump"].isupper() and rows[0]["host"] == "local" and rows[2]["host"] == "box"
    assert hop.age(rows[1]["since"]) == "3d"


def test_closed_section_follows_the_live_list():
    """A folder live in the cache but closed in hop's list shows; a live one in hop's list does not."""
    cache, mem = sample_state()
    rows = hop.closed_items(cache, mem, [], [], {})
    assert "just-os" in [r["name"] for r in rows]
    t = term(1, "a", "idle")
    t["address"], t["cwd"] = "box/t1", "/srv/web"
    assert "web" not in [r["name"] for r in hop.closed_items(cache, mem, [t], [], {})]
    assert hop.closed_items(None, {}, [], [], {}) is None  # no perchd data yet


def test_c_toggles_the_section_and_a_key_opens_through_perchd(monkeypatch):
    import asyncio
    cache, mem = sample_state()
    monkeypatch.setattr(hop.folders, "read_state", lambda: (cache, mem))
    pokes = []
    monkeypatch.setattr(hop.hub, "poke", lambda cmd: pokes.append(cmd) or "ok")

    async def go():
        h = hop.Hop()
        h.tty = False
        h.mode = "pick"

        async def hide():
            h.mode, h.show_closed, h.closed = None, False, []
        h.hide = hide
        h.terms = []
        h.toggle_closed()
        assert h.show_closed and [r["name"] for r in h.listed()][0] == "sdk"
        row = next(r for r in h.listed() if r["name"] == "garden")
        for ch in row["jump"]:
            h.type_letter(ch)
        for _ in range(20):
            await asyncio.sleep(0.01)
            if pokes:
                break
        return h
    h = asyncio.run(go())
    assert pokes == ["open local /p/garden"] and not h.show_closed


# ---------------------------------------------------------------- saved keys
def shown(rows, saved, **kw):
    hop.assign_keys(rows, saved, **kw)
    return [r["jump"] for r in rows]


def test_key_is_kept_when_others_open_and_close():
    saved = {}
    assert shown([row("/p/sdk")], saved) == ["s"]
    assert shown([row("/p/solar"), row("/p/sdk")], saved) == ["o", "s"]  # sdk keeps s
    assert shown([row("/p/solar")], saved) == ["o"]  # sdk closed
    assert shown([row("/p/sso"), row("/p/sdk")], saved)[1] == "s"  # reopened
    assert saved["/p/sdk"] == "s"
    check_prefix_free(list(saved.values()))


def test_saved_keys_run_out_of_single_letters():
    saved = {}
    got = shown([row(f"/p/{c}x{n}") for n, c in enumerate(hop.POOL * 3)], saved)
    assert sum(len(k) == 1 for k in got) == hop.SINGLES and max(map(len, got)) == 2
    check_prefix_free(got)


def test_closed_rows_show_saved_keys_and_temporary_ones_do_not_clash():
    saved = {}
    shown([row("/p/sdk"), row("/p/mail")], saved)
    live = shown([row("/p/mail")], saved)
    before = dict(saved)
    closed = [row("/p/sdk"), row("/p/solar"), row("/p/sso", "box"), row("/p/mail", "box")]
    got = shown(closed, saved, live=live)
    assert got[0] == saved["/p/sdk"] and got[3] == saved["/p/mail"].upper()
    assert len(got[1]) == len(got[2]) == 2 and got[2].isupper()
    check_prefix_free(live + got)
    assert saved == before  # closed rows save nothing


def test_twins_share_the_letters_but_no_two_rows_the_same_key():
    saved = {}
    got = shown([row("/p/mail"), row("/p/mail", "box"), row("/p/mail", "box2"), row("/p/mail")], saved)
    assert got[:2] == ["m", "M"] and list(saved) == ["/p/mail"]
    check_prefix_free(got)
    assert not {"m", "M"} & {k[0] for k in got[2:]}, got


def test_symlinked_folder_has_the_same_key(tmp_path):
    (tmp_path / "assistant").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "assistant")
    saved = {}
    assert shown([row(str(tmp_path / "assistant"))], saved) == shown([row(str(tmp_path / "link"))], saved)
    assert len(saved) == 1


def test_row_without_a_folder_is_known_by_its_label():
    saved = {}
    shown([{"label": "workspace", "machine": None, "path": ""}], saved)
    assert list(saved) == ["label:workspace"]


def test_keys_persist_in_the_file(keys_file):
    assert hop.load_keys() == {}
    saved = {}
    assert hop.assign_keys([row("/p/sdk")], saved)
    hop.save_keys(saved)
    assert hop.load_keys() == saved == json.loads(keys_file.read_text())
    assert not hop.assign_keys([row("/p/sdk")], saved)
    keys_file.write_text('{"/a": "s", "/b": "sd", "/c": "j", "/d": 3, "/e": "d"}')
    assert hop.load_keys() == {"/a": "s", "/e": "d"}
    keys_file.write_text("broken")
    assert hop.load_keys() == {}


def test_refresh_saves_and_a_new_hop_reads_it(keys_file):
    import asyncio

    class HC:
        async def call(self, method, params=None):
            return {"terminals": [term(1, "a", "idle")]} if method == "terminal.list" else {"value": {}}

    h = hop.Hop()
    h.tty, h.hc = False, HC()
    asyncio.run(h.refresh())
    assert json.loads(keys_file.read_text()) == {"/p/just-os": h.items[0]["jump"]}
    assert hop.Hop().keys == h.keys


# ---------------------------------------------------------------- where you are (Alt+Up/Down)
def test_current_space_tells_twins_apart_by_machine():
    """just-mail here and just-mail on x1: the hc-tui title names only "just-mail"; stepping
    perchd → just-mail @x1 → server @x1 must highlight in list order, not the local twin."""
    def t(addr, space, cwd):
        return {"address": addr, "created_ms": int(addr.rsplit("t", 1)[1]), "cwd": cwd,
                "status": {"state": "idle"}, "labels": {"herdr.space": space}}
    terms = [t("t1", "a", "/p/just-mail"), t("t2", "e", "/p/sdypy"), t("t5", "b", "/p/perchd"),
             t("x1/t3", "c", "/p/just-mail"), t("x1/t4", "d", "/p/server")]
    h = hop.Hop()
    h.terms = terms
    h.spaces, h.items = hop.build(terms, {})
    names = [it["name"] for it in h.items]
    assert names == ["just-mail", "sdypy", "perchd", "just-mail @x1", "server @x1"], names

    def at(title, focus):
        h.hct_title, h.doc = title, {"focus": focus}
        return h.current_index()

    assert at(": just-mail", "x1/t3") == 3          # focus settles the twin
    assert at(": just-mail", "t5") == 3             # focus one step behind (on perchd): nearest twin
    assert at("x1-host: just-mail", "t2") == 3      # a foreign hostname beats the nearer local twin
    assert at(f"{hop.HOST}: just-mail", "x1/t3") == 3  # focus still wins over the title's host
    assert at(f"{hop.HOST}: just-mail", "x1/t4") == 0  # stale focus on x1: our hostname picks the local twin
    assert at(": server", "x1/t3") == 4             # the title wins over a lagging focus
    assert at(": just-mail", "t1") == 0
    assert at(": perchd", "t1") == 2


def test_gone_local_folder_is_not_listed(monkeypatch):
    from perchd import folders
    monkeypatch.setattr(folders, "exists", lambda path: path != "/gone/x")
    mem = {"local:/gone/x": {"name": "x", "path": "/gone/x", "machine": None, "last_activity": "2099-01-01T00:00:00+00:00"},
           "local:/here/y": {"name": "y", "path": "/here/y", "machine": None, "last_activity": "2099-01-01T00:00:00+00:00"}}
    rows = folders.folder_rows(mem, {}, {}, set())
    assert [r["path"] for r in rows] == ["/here/y"]


def test_symlinked_folder_is_listed_once(tmp_path):
    from perchd import folders
    real = tmp_path / "assistant"; real.mkdir()
    link = tmp_path / "link"; link.symlink_to(real)
    mem = {f"local:{real}": {"name": "assistant", "path": str(real), "machine": None, "last_activity": "2099-01-01T00:00:00+00:00"},
           f"local:{link}": {"name": "assistant", "path": str(link), "machine": None, "last_activity": "2099-01-02T00:00:00+00:00"}}
    rows = folders.folder_rows(mem, {}, {}, set())
    assert [r["path"] for r in rows] == [str(real)]
    assert rows[0]["seen"] == "2099-01-02T00:00:00+00:00"
