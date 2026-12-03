"""Make the README screenshots from fake data.

Run from the repository root:

    uv run python scripts/screenshots.py

It starts the hub (AutorunApp) headless with PERCHD_HOME in a temporary
folder and HOME set to a fake /home/alice, and replaces the hub's data
sources with demo data: `AutorunApp.call` (every `perchd ...` call, local or
over ssh), `AutorunApp.conversation` (the preview) and the hc backend
(`HcBackend.snapshot`, `read`). No ssh, hc, cswap or claude runs, and nothing
under the real ~/.config/perchd or ~/.local/state/perchd is read or written.

Output: docs/img/*.png, Textual's SVG screenshots rendered by headless
Chromium (an SVG is kept instead when Chromium is not installed).
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "img"
SIZE = (160, 45)
TMP = Path(tempfile.mkdtemp(prefix="perchd-demo-"))
SVG = TMP / "svg"  # Textual's SVGs; only the PNGs are kept
HOME = "/home/alice"

# Before perchd is imported: every perchd path goes to TMP, `~` means the fake home.
os.environ["PERCHD_HOME"] = str(TMP)
os.environ["HOME"] = HOME
sys.path.insert(0, str(ROOT / "src"))

from perchd import backend as hc  # noqa: E402
from perchd import tui  # noqa: E402
from perchd.tui import AutorunApp, HomeScreen, InboxScreen, ProjectScreen  # noqa: E402

NOW = datetime.now(timezone.utc)
HOSTS = ["local", "server1", "server2"]
P = f"{HOME}/projects"


def ago(minutes=0, hours=0, days=0):
    return (NOW - timedelta(minutes=minutes, hours=hours, days=days)).isoformat(timespec="seconds")


def sid(n):
    return f"{n:08x}-1c2d-4e5f-8a9b-{n:012x}"


# ---------------------------------------------------------------- accounts and budget
CURVE = [5, 5, 5, 5, 5, 25, 50]  # allowance per day of the account's own week, % of the weekly quota
DAY_INDEX = 6  # today is day 6 of each account's weekly window (weekly reset in about 2 days)
ACCOUNTS = [  # (email, alias, 5h %, 7d %, pace marker, spend per past day, spend today)
    ("alice@example.com", "personal", 22, 41, 71, [3.1, 4.8, 2.2, 5.0, 3.4], 22.5),
    ("alice.work@example.com", "work", 64, 52, 74, [4.6, 4.9, 4.4, 4.8, 4.7], 24.0),
]
NUMBERS = {"local": ("1", "2"), "server1": ("2", "1"), "server2": ("1", "2")}  # cswap numbers differ per machine
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
RESET = NOW + timedelta(days=8 - DAY_INDEX, hours=1)  # the weekly reset of both accounts


def allowed(day):
    """Cumulative allowance up to and including day `day` (1..7)."""
    return float(sum(CURVE[:day]))


def accounts(host):
    out = []
    for (email, alias, h5, d7, pace, _, spent), num in zip(ACCOUNTS, NUMBERS[host]):
        ok = d7 < allowed(DAY_INDEX)
        out.append({"number": num, "email": email, "alias": alias, "h5": h5, "d7": d7, "expected": pace,
                    "h5_reset": ago(minutes=-130), "d7_reset": RESET.isoformat(timespec="seconds"),
                    "disabled": False, "usage_status": "ok", "spend_today": spent, "cap": CURVE[DAY_INDEX - 1],
                    "allowed": allowed(DAY_INDEX), "weekday": DAYS[NOW.weekday()], "day_index": DAY_INDEX,
                    "eligible": ok, "reason": None if ok else "weekly allowance so far reached"})
    return sorted(out, key=lambda a: int(a["number"]))


def budget():
    out = []
    for email, alias, _, d7, _, past_spent, spent_today in ACCOUNTS:
        start = NOW.date() - timedelta(days=DAY_INDEX - 1)
        days = []
        for i in range(7):
            d = start + timedelta(days=i)
            spent = past_spent[i] if i < DAY_INDEX - 1 else spent_today if i == DAY_INDEX - 1 else None
            days.append({"day": i + 1, "date": d.isoformat(), "weekday": DAYS[d.weekday()], "cap": float(CURVE[i]),
                         "allowed": allowed(i + 1), "today": i == DAY_INDEX - 1, "past": i < DAY_INDEX,
                         "spent": spent})
        out.append({"number": "1", "email": email, "alias": alias, "days": days, "cap_sum": float(sum(CURVE)),
                    "week_used": d7, "allowed": allowed(DAY_INDEX), "reset": RESET.isoformat(timespec="seconds")})
    return out


CONFIG = {"start_time": "17:00", "end_time": "07:00", "allowance_curve": CURVE, "allowance": {},
          "max_5h_pct": 80.0, "max_7d_pct": 95.0, "max_minutes": 45, "paused": False, "claude_cmd": "claude",
          "cswap_cmd": "cswap", "timezone": "", "inbox": ["~/inbox"]}


def project(name, path, prio, state, done, total, account="auto", blocked=None, last=None, sync=""):
    return {"name": name, "path": path, "roadmap": "ROADMAP.md", "account": account, "priority": prio,
            "enabled": True, "paused": state == "paused", "archived": False, "marked": True, "state": state,
            "blocked": blocked, "done": done, "total": total, "runs_today": 1 if last else 0, "last_run": last,
            "sync": sync}


def run(hours, summary, ok=True):
    return {"project": "", "start": ago(hours=hours, minutes=40), "end": ago(hours=hours), "exit": 0 if ok else 1,
            "account": "alice@example.com", "summary": summary, "log": "/dev/null"}


PROJECTS = {
    "local": [project("web-app", f"{P}/web-app", 60, "running", 7, 12,
                      last=run(14, "Added input validation to the signup form; tests pass."))],
    "server1": [project("sensor-firmware", f"{P}/sensor-firmware", 80, "needs sync", 4, 9,
                        account="alice.work@example.com", sync="local branch has diverged from origin",
                        last=run(20, "Ported the I2C driver to the new HAL.")),
                project("data-pipeline", f"{P}/data-pipeline", 40, "done", 15, 15,
                        last=run(16, "Ticked the last roadmap item: nightly export to Parquet."))],
    "server2": [project("ml-experiments", f"{P}/ml-experiments", 30, "paused", 2, 6)],
}


RUN_SID = sid(60)
RUNNING = {"local": {  # running.json of the scheduled run, plus what status() adds to it
    "project": "web-app", "account": "alice@example.com", "started": (NOW - timedelta(minutes=95)).astimezone().isoformat(timespec="seconds"), "host": "local", "pid": 4242,
    "session_id": RUN_SID, "manual": False, "sync": "",
    "limits": {"d7": 41, "allowed": allowed(DAY_INDEX), "h5": 22, "max_5h": 80.0, "max_7d": 95.0,
               "reset": RESET.astimezone().strftime("%a %H:%M"), "manual": False, "window_end": "07:00"},
    "commits": 3, "last_ts": ago(minutes=12), "last": "Validate the signup form on the server side"}}


def status(host):
    run = RUNNING.get(host)
    return {"host": host, "now": NOW.isoformat(timespec="seconds"), "timer": True, "config": CONFIG,
            "window": {"inside": True, "opens_in_min": 0}, "accounts": accounts(host),
            "projects": PROJECTS[host], "budget": budget(), "running": run,
            "decision": {"project": None, "reason": "web-app is running" if run else "already running web-app"},
            "samples": []}


# ---------------------------------------------------------------- live terminals (hc)
def term(addr, cwd, state=None, title="", session=None, turn=None, space="sp-main"):
    t = {"address": addr, "state": "live", "cwd": cwd, "title": title, "turn": turn,
         "labels": {"herdr.space": space, "claude.cwd": cwd}}
    if state:
        t["status"] = {"app": "claude", "state": state}
        t["labels"]["claude.session"] = session
    return t


SNAPSHOT = {"doc": None, "apps": {}, "terminals": [
    term("t1", f"{P}/thesis", "working", "Fix overlapping labels in figure 4.2", sid(1), 6, "sp-thesis"),
    term("t3", f"{P}/thesis", space="sp-thesis"),
    term("t4", f"{P}/web-app", space="sp-web"),
    term("t5", f"{P}/web-app", "blocked", "Migrate tests to pytest fixtures", sid(4), 4, "sp-web"),
    term("t6", f"{P}/dotfiles", space="sp-misc"),
    term("t7", f"{HOME}/inbox", "working", "Summarise a long config file", sid(40), 2, "sp-inbox"),
    term("server1/t2", f"{P}/sensor-firmware", "working", "Debounce the button interrupt", sid(5), 11, "sp-fw"),
    term("server1/t3", f"{P}/sensor-firmware", space="sp-fw"),
    term("server2/t1", f"{P}/ml-experiments", "done", "Compare two learning-rate schedules", sid(7), 5, "sp-ml"),
]}

RECENT = {
    "local": [(f"{P}/dotfiles", ago(days=2)), (f"{P}/blog", ago(days=5)), (f"{P}/thesis", ago(minutes=3)),
              (f"{P}/web-app", ago(minutes=1)), (f"{P}/course-notes", ago(hours=9)),
              (f"{P}/photo-sorter", ago(days=8))],
    "server1": [(f"{P}/data-pipeline", ago(hours=16)), (f"{P}/sensor-firmware", ago(minutes=2)),
                (f"{P}/cli-tool", ago(days=1, hours=4))],
    "server2": [(f"{P}/api-docs", ago(days=3)), (f"{P}/ml-experiments", ago(hours=1)),
                (f"{P}/homelab", ago(days=6))],
}

SUMMARY = {"local": {"web-app": {"tokens_today": 412_000}},
           "server1": {"sensor-firmware": {"tokens_today": 1_830_000}, "data-pipeline": {"tokens_today": 96_000}},
           "server2": {"ml-experiments": {"tokens_today": 0}}}


# ---------------------------------------------------------------- past sessions, inbox, preview
def past(n, title, prompt, when, tok, acct="1"):
    return {"id": sid(n), "file": f"{HOME}/.claude/projects/demo/{sid(n)}.jsonl", "prompt": prompt, "title": title,
            "last_activity": when, "tokens": tok, "cache_read": tok * 9, "tokens_today": 0,
            "messages": tok // 9000 + 3, "account": acct, "profile_account": None}


PAST = {
    f"{P}/web-app": [
        past(60, "Validate the signup form", "You are running unattended. Continue this project.", ago(minutes=12), 275_000),
        past(11, "Fix the date format in CSV export", "Exported dates use the US format.", ago(hours=5), 184_000),
        past(12, "Speed up the product search query", "Search takes 3 s on the staging data.", ago(days=1), 362_000, "2"),
        past(13, "Write a README section on deployment", "Add deployment steps to the README.", ago(days=1, hours=6), 58_000),
        past(14, "Replace moment.js with date-fns", "Can we drop moment.js?", ago(days=3), 221_000, "2"),
        past(15, "Dark mode for the settings page", "Add a dark mode toggle.", ago(days=4), 149_000),
        past(16, "Upgrade to the new router API", "Upgrade the router.", ago(days=6), 507_000, "2"),
        past(17, "Flaky login test on CI", "The login test fails 1 in 10 runs.", ago(days=9), 96_000),
    ],
}

INBOX = {
    "local": {"folders": [f"{HOME}/inbox"], "sessions": [
        {"id": sid(41), "inbox": f"{HOME}/inbox", "title": "Fix a failing pytest fixture",
         "prompt": "Why does this fixture run twice?", "last_activity": ago(hours=3), "suggest": f"{P}/web-app"},
        {"id": sid(42), "inbox": f"{HOME}/inbox", "title": "Explain a regex for log lines",
         "prompt": "What does this regex match?", "last_activity": ago(hours=6), "suggest": None},
        {"id": sid(43), "inbox": f"{HOME}/inbox", "title": "Compare two plotting libraries",
         "prompt": "matplotlib or plotly for a report?", "last_activity": ago(days=1), "suggest": None},
        {"id": sid(44), "inbox": f"{HOME}/inbox", "title": "Draft a reply about the meeting time",
         "prompt": "Help me answer this email politely.", "last_activity": ago(days=2), "suggest": None},
        {"id": sid(45), "inbox": f"{HOME}/inbox", "title": "Shell one-liner to rename photos",
         "prompt": "Rename IMG_*.jpg by date taken.", "last_activity": ago(days=4), "suggest": None},
        {"id": sid(46), "inbox": f"{HOME}/inbox", "title": "Old question about SSH keys",
         "prompt": "ed25519 or rsa?", "last_activity": ago(days=30), "suggest": None},
    ]},
    "server1": {"folders": [f"{HOME}/inbox"], "sessions": [
        {"id": sid(47), "inbox": f"{HOME}/inbox", "title": "Convert units in a CSV column",
         "prompt": "Column 3 is in psi; convert it to kPa.", "last_activity": ago(hours=5), "suggest": None},
        {"id": sid(48), "inbox": f"{HOME}/inbox", "title": "Why is the disk full?",
         "prompt": "df says / is at 97%.", "last_activity": ago(days=1, hours=3), "suggest": None},
    ]},
    "server2": {"folders": [f"{HOME}/inbox"], "sessions": []},
}

NOTES = {sid(43): "decide before Friday", sid(12): "check on staging again"}

CONVERSATION = [
    {"k": "user", "t": "The tests in tests/test_orders.py still build their own database. "
                       "Move them to the shared pytest fixtures in conftest.py."},
    {"k": "tools", "t": "read 4 files · edited 2 files · ran 3 commands"},
    {"k": "ai", "t": "Moved the six order tests to the `db` and `client` fixtures from conftest.py.\n"
                     "The tests no longer create their own database, and the suite runs in 4.1 s instead of 9.8 s.\n"
                     "All 48 tests pass.", "cut": False},
    {"k": "user", "t": "Good. Do the same for tests/test_users.py."},
    {"k": "tools", "t": "read 2 files · edited 1 file · ran 2 commands"},
    {"k": "ai", "t": "test_users.py now uses the shared fixtures too. Two tests depended on a user\n"
                     "that the old setup created by hand. I can add a `user` fixture to conftest.py,\n"
                     "or create the user inside those two tests.\n"
                     "Which do you prefer?", "cut": False},
]


# ---------------------------------------------------------------- the fake data sources
async def fake_call(self, host, *args, timeout=15, stdin=None):
    """`perchd ARGS` on `host`, answered from the demo data."""
    if args[:1] == ("status",):
        return True, json.dumps(status(host))
    if args[:2] == ("sessions", "--recent"):
        return True, json.dumps([{"path": p, "last_activity": t, "sessions": 3} for p, t in RECENT[host]])
    if args == ("sessions", "--json"):
        return True, json.dumps(SUMMARY[host])
    if args[:2] == ("sessions", "--json"):
        return True, json.dumps(PAST.get(args[2], []))
    if args[:1] == ("inbox",):
        return True, json.dumps(INBOX[host])
    if args[:1] == ("roots",):
        return True, json.dumps({p: p for p in args[2:]})
    return False, f"demo: perchd {' '.join(args)} is not faked"


RUN_CONVERSATION = [
    {"k": "user", "t": "You are running unattended. Continue this project: find its plan and do the next item."},
    {"k": "tools", "t": "read 6 files · edited 3 files · ran 5 commands"},
    {"k": "ai", "t": "Next roadmap item: input validation for the signup form.\n"
                     "Added server-side checks for email and password length, with tests.\n"
                     "Committed 3 changes; moving on to the rate limit for the login route.", "cut": False},
]


async def fake_conversation(self, machine, ref):
    if ref == RUN_SID:
        return {"id": ref, "file": "", "items": RUN_CONVERSATION}, None
    return {"id": ref, "file": "", "items": CONVERSATION}, None


async def fake_snapshot(self):
    return SNAPSHOT


async def fake_read(self, target, lines=20):
    return "(demo)"


AutorunApp.call = fake_call
AutorunApp.conversation = fake_conversation
hc.HcBackend.snapshot = fake_snapshot
hc.HcBackend.read = fake_read
hc.HcBackend.hc_tui_running = staticmethod(lambda: True)


def write_config():
    cdir, sdir = TMP / "config", TMP / "state"
    cdir.mkdir(parents=True)
    sdir.mkdir(parents=True)
    (cdir / "hosts.toml").write_text('hosts = ["local", "server1", "server2"]\n')
    (cdir / "config.toml").write_text('inbox = ["~/inbox"]\n')
    (sdir / "hub.json").write_text(json.dumps({"folders": {}, "notes": NOTES, "done": {}}))


async def settle(pilot, n=6):
    for _ in range(n):
        await pilot.pause(0.1)


async def shoot():
    OUT.mkdir(parents=True, exist_ok=True)
    SVG.mkdir(parents=True, exist_ok=True)
    app = AutorunApp()
    shots = []

    async def save(name, pilot, rows=SIZE[1]):
        if app.size.height != rows:
            await pilot.resize_terminal(SIZE[0], rows)
            await settle(pilot)
        app.save_screenshot(f"{name}.svg", str(SVG))
        shots.append(name)

    async with app.run_test(size=SIZE) as pilot:
        await settle(pilot, 10)
        home = app.screen
        assert isinstance(home, HomeScreen)
        home.refresh_view()
        await settle(pilot)
        await save("home", pilot, 30)

        # A project: its live and past sessions, the preview and the autorun strip.
        home.query_one(tui.DataTable).move_cursor(row=home.rows.index(f"local:{P}/web-app"))
        home.moved = True
        await pilot.press("l")
        await settle(pilot, 10)
        assert isinstance(app.screen, ProjectScreen)
        t = app.screen.query_one(tui.DataTable)
        t.move_cursor(row=[r["key"] for r in app.screen.rows].index("live:t5"))
        await settle(pilot, 8)
        await save("project", pilot, 45)
        await pilot.press("h")
        await settle(pilot)

        await pilot.press("i")
        await settle(pilot)
        assert isinstance(app.screen, InboxScreen)
        await pilot.press("j")
        await settle(pilot)
        await save("inbox", pilot, 22)
        await pilot.press("h")
        await settle(pilot)

        await pilot.press("b")
        await settle(pilot)
        await save("budget", pilot, 20)
        await pilot.press("h")
        await settle(pilot)

        await pilot.press("c")
        await settle(pilot)
        await save("accounts", pilot, 14)
        app.exit()
    return shots


def to_png(name, width=1600):
    """PNG of an SVG as a browser shows it in an <img> (as GitHub does); rsvg-convert drops Textual's spaces."""
    browser = shutil.which("chromium") or shutil.which("google-chrome-stable") or shutil.which("google-chrome")
    svg, png = SVG / f"{name}.svg", OUT / f"{name}.png"
    if not browser:
        shutil.copy(svg, OUT)
        return print(f"no chromium: kept docs/img/{name}.svg instead of a PNG", file=sys.stderr)
    _, _, w, h = map(float, svg.read_text().split('viewBox="', 1)[1].split('"', 1)[0].split())
    height = round(width * h / w)
    with tempfile.TemporaryDirectory() as d:
        page = Path(d) / "page.html"
        page.write_text(f'<html><body style="margin:0;background:#1a1b26">'
                        f'<img src="{svg.as_uri()}" width="{width}" height="{height}"></body></html>')
        subprocess.run([browser, "--headless", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={d}/profile",
                        "--force-device-scale-factor=1", f"--window-size={width},{height}",
                        f"--screenshot={png}", page.as_uri()], check=True, capture_output=True)


def main():
    write_config()
    try:
        shots = asyncio.run(shoot())
        for s in shots:
            to_png(s)
            print(f"docs/img/{s}.png")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
