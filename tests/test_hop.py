"""hop's rows and key assignment."""

from perchd import hopd as hop


def keys(local, remote=()):
    items = [{"label": n, "machine": None} for n in local] + [{"label": n, "machine": "box"} for n in remote]
    hop.assign_keys(items)
    return [it["jump"] for it in items]


def check_prefix_free(got):
    for i, a in enumerate(got):
        assert a and not any(b.startswith(a) for j, b in enumerate(got) if j != i), got


def test_keys_from_names():
    got = keys(["just-os", "just-mail", "garden-planner", "sdk", "solar-report", "just-doc", "just-chat",
                "home-server"], ["just-mail", "server"])
    assert got == ["o", "m", "g", "sd", "so", "d", "a", "se", "M", "S"], got
    check_prefix_free(got)


def test_keys_clashes():
    """Identical names, a code that starts another one, and names without usable letters."""
    got = keys(["mail", "mail", "os", "osa", "~", "hq"], ["mail"])
    check_prefix_free(got)
    assert got[-1] == "M" and got[4:6] == ["a", "s"], got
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
    hop.assign_keys(items)
    (it,) = items
    assert (it["name"], it["jump"], it["state"], it["desc"]) == ("just-os", "o", "waiting",
                                                                 "needs you"), it
    assert len(it["tabs"]) == 3 and it["active"] == 2 and it["members"] == ["t1", "t2", "t3"], it
    assert hop.tab_strip(it, 20)[1] == "1· 2◐ 3●" and hop.tab_strip(it, 6)[1] == "1· …"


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
    hop.assign_keys(live)
    rows = hop.closed_items(cache, mem, terms, live)
    assert [(r["machine"], r["name"]) for r in rows] == [(None, "sdk"), (None, "garden"), ("box", "mail"), ("box", "web")]
    keys_ = [it["jump"] for it in live] + [r["jump"] for r in rows]
    check_prefix_free(keys_)
    assert not any("c" in k.lower() for k in keys_), keys_
    assert rows[2]["jump"].isupper() and rows[0]["host"] == "local" and rows[2]["host"] == "box"
    assert hop.age(rows[1]["since"]) == "3d"


def test_closed_section_follows_the_live_list():
    """A folder live in the cache but closed in hop's list shows; a live one in hop's list does not."""
    cache, mem = sample_state()
    rows = hop.closed_items(cache, mem, [], [])
    assert "just-os" in [r["name"] for r in rows]
    t = term(1, "a", "idle")
    t["address"], t["cwd"] = "box/t1", "/srv/web"
    assert "web" not in [r["name"] for r in hop.closed_items(cache, mem, [t], [])]
    assert hop.closed_items(None, {}, [], []) is None  # no perchd data yet


def test_keys_avoid_the_reserved_ones():
    items = [{"label": n, "machine": None} for n in ["osmium", "sdx", "abc"]]
    hop.assign_keys(items, reserved=["o", "sd"])
    got = [it["jump"] for it in items]
    check_prefix_free(got + ["o", "sd"])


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


def test_closed_keys_stay_short_with_many_twins():
    from perchd import hopd
    rows = [{"label": n, "machine": None} for n in ["assistant", "assistant", "visja-dinamika", "visja-dinamika"] * 8]
    reserved = list("osmdtiyauxzn")
    hopd.assign_keys(rows, reserved=reserved)
    hopd.short_keys(rows, reserved)
    js = [r["jump"] for r in rows]
    assert max(map(len, js)) <= 2
    allk = js + reserved
    assert not any(i != j and b.startswith(a) for i, a in enumerate(allk) for j, b in enumerate(allk))
