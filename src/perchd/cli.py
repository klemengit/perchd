"""Command-line interface for perchd."""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import tarfile
import sys
import tempfile
from pathlib import Path

from perchd import core

UNIT = """[Unit]
Description=perchd autorun tick

[Service]
Type=oneshot
ExecStart={exe} tick
"""
TIMER = """[Unit]
Description=perchd autorun tick every 15 minutes

[Timer]
OnCalendar=*:0/15
Persistent=true

[Install]
WantedBy=timers.target
"""


def cmd_set(args):
    """Handle `set KEY VALUE` and `set project NAME KEY VALUE`."""
    cfg = core.load_config()
    a = args.args
    if a[0] == "cap" and len(a) == 4:  # set cap ACCOUNT DAY PCT|default; ACCOUNT = email (or a local number)
        if a[2] not in ("1", "2", "3", "4", "5", "6", "7"):
            sys.exit(f"day must be 1..7, the day of the account's own week counted from its weekly reset"
                     f" (got {a[2]}; weekday names are no longer used)")
        email = account_email(cfg, a[1])
        own = cfg.setdefault("allowance", {}).setdefault(email, {})
        if a[3] == "default":
            own.pop(a[2], None)
            if not own:
                cfg["allowance"].pop(email)
            if not cfg["allowance"]:
                cfg.pop("allowance")
        else:
            v = core.parse_value(a[3])
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                sys.exit(f"allowance must be a number, 0 or more, or 'default' (got {a[3]})")
            own[a[2]] = v
    elif a[0] == "project" and len(a) == 4:
        if a[1] not in cfg["projects"]:
            sys.exit(f"unknown project {a[1]}")
        v = core.parse_value(a[3])
        key = "marked" if a[2] == "enabled" else a[2]  # older hubs send `enabled`
        cfg["projects"][a[1]][key] = account_email(cfg, str(v)) if key == "account" else v
    elif len(a) == 2:
        v = core.parse_value(a[1])
        if a[0] == "max_parallel_runs" and (type(v) is not int or not 1 <= v <= core.MAX_PARALLEL):
            sys.exit(f"max_parallel_runs must be a whole number, 1 to {core.MAX_PARALLEL}")
        if a[0] == "allowance_curve" and not core.valid_curve(v):
            sys.exit("allowance_curve must be a list of 7 numbers, 0 or more, e.g. '[5,5,5,5,5,25,50]'")
        cfg[a[0]] = v
    else:
        sys.exit("usage: set KEY VALUE | set project NAME KEY VALUE | set cap ACCOUNT DAY(1-7) PCT")
    core.save_config(cfg)


def _dur(a, b):
    """'1h 05m' between two ISO times."""
    from datetime import datetime

    m = int((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() // 60)
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


def _indent(text, n=4):
    return "\n".join(" " * n + ln for ln in text.splitlines())


def format_show(d):
    """The dict of core.show as readable text."""
    c, out = d["config"], []
    out.append(f"{d['name']}: {d['state']}  ({d['progress']['done']}/{d['progress']['total']} roadmap items,"
               f" {d['runs_today']} runs today)")
    flags = [k for k in ("paused", "marked", "archived") if c[k]] or ["none"]
    out.append(f"  path {c['path']}  roadmap {c['roadmap']}\n  account {c['account']}  priority {c['priority']}"
               f"  prompt {c['prompt']}  flags {', '.join(flags)}")
    if d.get("finished"):
        out.append("DONE:\n" + _indent(d["finished"], 2))
    if d["blocked"]:
        out.append("BLOCKED:\n" + _indent(d["blocked"], 2))
    if d.get("pending_note"):
        out.append("pending note (goes before the next run):\n" + _indent(d["pending_note"], 2))
    if d["needs_sync"]:
        out.append(f"needs sync: {d['needs_sync']}")
    r = d["running"]
    if r:
        out.append(f"running since {r['started']} ({'by hand' if r.get('manual') else 'scheduled'}),"
                   f" account {r['account']}, session {r.get('session_id')}")
        if r.get("note"):
            out.append(f"  note: {r['note']}")
        lim = r.get("limits")
        if lim:
            out.append(f"  usage 7d {lim['d7']}% of {lim['allowed']}% allowed, 5h {lim['h5']}% (limits {lim['max_5h']}/{lim['max_7d']}%)")
        if r.get("commits"):
            out.append(f"  {r['commits']} commits, last: {r['last']}")
        agents = (r.get("activity") or {}).get("agents")
        if agents:
            n = sum(a["state"] == "running" for a in agents)
            out.append(f"  agents: {n} running, {len(agents) - n} done")
        if r.get("step"):
            out.append("  now:\n" + _indent(r["step"]))
    last = d["last_run"]
    if last:
        out.append(f"last run {last['start']} to {last['end']} ({_dur(last['start'], last['end'])}),"
                   f" exit {last['exit']}: {last['end_reason']}"
                   + ("  by hand" if last.get("manual") else ""))
        shared = f" (shared with {', '.join(last['parallel'])})" if last.get("parallel") else ""
        out.append(f"  account {last['account']}  7d {last.get('d7_before')}% -> {last.get('d7_after')}%{shared}"
                   + (f"  sync: {last['sync']}" if last.get("sync") else ""))
        if last.get("note"):
            out.append(f"  note: {last['note']}")
        out.append("  result:\n" + _indent(last.get("result") or "(none)"))
    else:
        out.append("no runs yet")
    return "\n".join(out)


def cmd_show(name, as_json):
    """Print the whole state of one project."""
    try:
        d = core.show(name)
    except KeyError:
        sys.exit(f"unknown project {name}; projects here: {', '.join(core.load_config()['projects']) or '(none)'}")
    print(json.dumps(d) if as_json else format_show(d))


def unknown_project(name):
    """Exit with the unknown-project message when `name` is not a project here."""
    projects = core.load_config()["projects"]
    if name not in projects:
        sys.exit(f"unknown project {name}; projects here: {', '.join(projects) or '(none)'}")


def run_now(name, note=None, quiet=False):
    """Start `perchd tick --project NAME` in the background unless the tick would refuse; return (ok, reason).

    A refusal prints `not started: REASON` to stderr and exits 1 (unless `quiet`).
    """
    unknown_project(name)
    ok, why = core.can_start(name)
    if not ok:
        if quiet:
            return False, why
        sys.exit(f"not started: {why}")
    subprocess.Popen([sys.executable, "-m", "perchd", "tick", "--project", name, *(["--note", note] if note else [])],
                     start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not quiet:
        print(f"starting {name}; its git copy is checked first" if name in core.needs_sync()
              else f"started {name} in background")
    return True, why


def cmd_answer(name, note):
    """Answer a blocked project: store the note, unblock it, start a run if the tick would."""
    unknown_project(name)
    if not (note or "").strip():
        sys.exit("the note is empty")
    question = core.blocked(core.load_config()["projects"][name])
    if question is None:
        sys.exit(f"{name} is not blocked (no .perchd/BLOCKED); nothing stored")
    core.store_note(name, f"You asked: {question}\nAnswer from the user: {note.strip()}")
    core.unblock(name)
    ok, why = run_now(name, quiet=True)
    print("The answer is kept; the run is starting." if ok
          else f"The answer is kept for the next run. Not started now: {why}.")


def skill_text():
    from importlib.resources import files

    return files("perchd").joinpath("skill/SKILL.md").read_text()


def skill_install(path="~/.claude/skills/perchd"):
    """Write the bundled SKILL.md into `path`; return the file."""
    d = Path(path).expanduser()
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(skill_text())
    return d / "SKILL.md"


def skill_check(path="~/.claude/skills/perchd"):
    """'missing', 'up to date' or 'differs' for the installed copy."""
    f = Path(path).expanduser() / "SKILL.md"
    if not f.exists():
        return f"not installed ({f}); perchd skill install writes it"
    return (f"installed copy is up to date ({f})" if f.read_text() == skill_text()
            else f"installed copy differs from this version ({f}); perchd skill install updates it")


def cmd_log(name):
    """Print the result text (or raw output) of the last run of a project."""
    rs = core.runs(name)
    if not rs:
        sys.exit(f"no runs for {name}")
    p = Path(rs[-1]["log"])
    text = p.read_text() if p.exists() else ""
    res = core._parse_result(text)
    print(f"{rs[-1]['start']}  exit {rs[-1]['exit']} ({core.end_reason(rs[-1])})  account {rs[-1]['account']}"
          + ("  by hand" if rs[-1].get("manual") else "") + "\n")
    print(res.get("result") or text or "(empty output)")
    err = p.with_suffix(".err")
    if err.exists() and err.read_text().strip():
        print("\n--- stderr ---\n" + err.read_text())


CSWAP_ALLOWED = {"list", "alias", "enable", "disable", "export", "import"}


def cmd_cswap(cfg, argv):
    """Pass a whitelisted command through to cswap and drop the usage cache."""
    if not argv or argv[0] not in CSWAP_ALLOWED:
        sys.exit(f"allowed cswap commands: {', '.join(sorted(CSWAP_ALLOWED))}")
    core.ensure_path(cfg)
    code = subprocess.run([cfg["cswap_cmd"], *argv]).returncode
    core.state("cswap_cache.json").unlink(missing_ok=True)
    sys.exit(code)


def add_account(cfg):
    """Interactive: log in to claude with another account, then register it with cswap.

    `cswap add` stores the currently logged-in claude account. A setup-token
    (`cswap add-token`) only has the `user:inference` scope, so cswap cannot
    read its usage % and the daily cap would not work; hence the login flow.
    """
    print("Log in with the account to add (browser or URL + code).", flush=True)
    core.ensure_path(cfg)
    if subprocess.run([cfg["claude_cmd"], "auth", "login", "--claudeai"]).returncode != 0:
        sys.exit("login failed")
    code = subprocess.run([cfg["cswap_cmd"], "add"]).returncode
    core.state("cswap_cache.json").unlink(missing_ok=True)
    sys.exit(code)


def cmd_add(args):
    """Add or update a project; the path must exist on this host."""
    path = Path(args.path).expanduser()
    if not path.is_dir():
        sys.exit(f"path does not exist on this host: {path}")
    cfg = core.load_config()
    args.account = account_email(cfg, args.account)
    old = cfg["projects"].get(args.name, core.PROJECT_DEFAULTS)
    new = {**old, "path": str(path.resolve()), "roadmap": args.roadmap, "account": args.account}
    if args.priority is not None:
        new["priority"] = args.priority
    if args.autorun is not None:
        new["marked"] = args.autorun == "on"
    cfg["projects"][args.name] = new
    core.save_config(cfg)
    if not (path / args.roadmap).exists():
        print(f"note: {args.roadmap} does not exist yet in {path}", file=sys.stderr)


def account_email(cfg, key):
    """'auto', an email, or this machine's cswap number turned into its email."""
    if key == "auto" or "@" in key:
        return key
    if key.isdigit():
        e = {a["number"]: e for e, a in core.sample(cfg).items()}.get(key)
        if e:
            return e
    sys.exit(f"account must be 'auto', an email, or a cswap account number on this machine (got {key})")


def cmd_stop():
    """End every resident hub on this machine: the window hub (perchd.sock) and the hc terminals labelled
    perchd.hub=1."""
    from perchd import window

    hubs = ["the window hub"] if window.poke("stop") is not None else []
    if shutil.which("hc"):
        r = subprocess.run(["hc", "ls", "--json", "--label", "perchd.hub=1"], capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit(r.stderr.strip() or "hc ls failed")
        terms = [t["address"] for t in json.loads(r.stdout or "{}").get("terminals", [])]
        for a in terms:
            subprocess.run(["hc", "kill", a], capture_output=True)
        hubs += terms
    print(f"stopped {', '.join(hubs)}" if hubs else "no resident hub running")


def version():
    from importlib.metadata import version as v
    return v("perchd")


def deploy(host, timer=False):
    """Build a wheel from this checkout, copy it to `host` and install it there with `uv tool install`.

    Only ssh and scp are used; the host needs uv on PATH or in ~/.local/bin. With
    `timer`, `perchd install-timer` runs there too. `perchd migrate` runs
    there first: it moves an old autorun config and state and replaces old
    autorun systemd units with perchd ones in the same timer state.
    """
    root = Path(__file__).resolve().parents[2]
    if not (root / "pyproject.toml").exists():
        sys.exit("deploy needs the perchd source checkout (pyproject.toml not found)")
    out = Path(tempfile.mkdtemp(prefix="perchd-wheel-"))
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(out), str(root)], check=True,
                   stdout=subprocess.DEVNULL)
    whl = next(out.glob("*.whl"))
    print(f"local:  perchd {version()} -> {whl.name}", flush=True)
    remote = f"/tmp/{whl.name}"
    subprocess.run(["scp", "-q", str(whl), f"{host}:{remote}"], check=True)
    uv = "$(command -v uv || echo $HOME/.local/bin/uv)"  # ~/.local/bin is often not on a non-login PATH
    cmd = (f"{uv} tool install --force --quiet {remote} && rm -f {remote}"
           f" && $HOME/.local/bin/perchd migrate --as {shlex.quote(host)}"
           f" && echo \"{host}: perchd $($HOME/.local/bin/perchd version)\"")
    if timer:
        cmd += " && $HOME/.local/bin/perchd install-timer"
    cmd += (" && { [ ! -d $HOME/.claude ] || $HOME/.local/bin/perchd skill install; }")
    r = subprocess.run(["ssh", host, cmd])
    shutil.rmtree(out, ignore_errors=True)
    if r.returncode:
        sys.exit(f"deploy to {host} failed (exit {r.returncode})")
    if (Path.home() / ".claude").is_dir():
        print(f"local:  skill: wrote {skill_install()}")
    print(f"{host}: timer: {timer_state(host)}")


def timer_state(host):
    """The perchd timer on `host` as systemd reports it: 'enabled, next tick 09:15', 'disabled', 'not installed'."""
    q = ("systemctl --user is-enabled perchd.timer 2>/dev/null; echo; "
         "t=$(systemctl --user show perchd.timer -p NextElapseUSecRealtime --value 2>/dev/null); "
         "[ -n \"$t\" ] && date -d \"$t\" +@%s 2>/dev/null")
    r = subprocess.run(["ssh", host, q], capture_output=True, text=True)
    lines = [x.strip() for x in r.stdout.splitlines()]
    state = lines[0] if lines and lines[0] else "not-found"
    nxt = next((x for x in lines[1:] if x), "")
    if state in ("not-found", ""):
        return f"not installed (runs only with run-now; perchd deploy {host} --timer adds it)"
    if state != "enabled":
        return f"{state} (perchd deploy {host} --timer enables it)"
    if nxt.startswith("@"):
        from datetime import datetime

        t = datetime.fromtimestamp(int(nxt[1:]), core.zone(core.load_config()))
        return f"enabled, next tick {t:%H:%M}"
    return f"enabled, next tick {nxt or 'unknown'}"


def write_units():
    """Write perchd.service and perchd.timer (not enabled)."""
    exe = shutil.which("perchd") or f"{sys.executable} -m perchd"
    d = Path.home() / ".config/systemd/user"
    d.mkdir(parents=True, exist_ok=True)
    (d / "perchd.service").write_text(UNIT.format(exe=exe))
    (d / "perchd.timer").write_text(TIMER)
    subprocess.run(["systemctl", "--user", "daemon-reload"])


def install_timer():
    """Write and enable the systemd user service and timer."""
    write_units()
    subprocess.run(["systemctl", "--user", "enable", "--now", "perchd.timer"])
    print("Timer enabled. On a server also run: loginctl enable-linger $USER")


def migrate_units():
    """Replace old autorun.service/.timer with perchd units in the same timer state; return report lines."""
    d = Path.home() / ".config/systemd/user"
    old = [d / "autorun.service", d / "autorun.timer"]
    if not any(p.exists() for p in old):
        return []
    r = subprocess.run(["systemctl", "--user", "is-enabled", "autorun.timer"], capture_output=True, text=True)
    was = r.stdout.strip() or "not-found"
    subprocess.run(["systemctl", "--user", "disable", "--now", "autorun.timer"], capture_output=True)
    subprocess.run(["systemctl", "--user", "stop", "autorun.service"], capture_output=True)
    for p in old:
        p.unlink(missing_ok=True)
    write_units()
    if was == "enabled":
        subprocess.run(["systemctl", "--user", "enable", "--now", "perchd.timer"], capture_output=True)
    return [f"removed autorun.service and autorun.timer (timer was {was})",
            f"installed perchd.service and perchd.timer ({'enabled' if was == 'enabled' else 'not enabled'})"]


CLIENT_CHOICES = ("auto", "hc-tui", "herdr-app", "attach")


def main():
    """Parse arguments and dispatch."""
    ap = argparse.ArgumentParser(prog="perchd", description="Without a command: open the hub (same as `perchd tui`).")
    ap.add_argument("--popup", action="store_true", help="with no command: open the hub as an hc-tui popup")
    ap.add_argument("--client", choices=CLIENT_CHOICES,
                    help="with no command: which client Enter acts on (overrides hosts.toml `client`)")
    ap.add_argument("--resident", action="store_true",
                    help="with no command: popup that hides instead of exiting (herdr app; see `perchd stop`)")
    ap.add_argument("--window", action="store_true",
                    help="with no command: resident hub in its own foot window on Hyprland (see `perchd show`)")
    ap.add_argument("--park", action="store_true", help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd")
    t = sub.add_parser("tick")
    t.add_argument("--dry-run", action="store_true")
    t.add_argument("--project", help=argparse.SUPPRESS)
    t.add_argument("--note", help=argparse.SUPPRESS)
    t.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)  # the run of a timer tick
    t.add_argument("--sync", help=argparse.SUPPRESS)
    st = sub.add_parser("status")
    st.add_argument("--json", action="store_true")
    st.add_argument("--as", dest="as_", metavar="HOST", help="the name the caller uses for this machine")
    sub.add_parser("version")
    sub.add_parser("hop", help="instant session switcher for hc-tui (see `perchd hop --help`)")  # run by perchd.main
    ro = sub.add_parser("roots", help="git root of each path on this machine (JSON {path: root})")
    ro.add_argument("paths", nargs="*")
    ro.add_argument("--json", action="store_true")
    dp = sub.add_parser("deploy", help="install this checkout on a host (uv build, scp, uv tool install)")
    dp.add_argument("host")
    dp.add_argument("--timer", action="store_true", help="also install the systemd timer there")
    sub.add_parser("set").add_argument("args", nargs="+")
    a = sub.add_parser("add")
    a.add_argument("name")
    a.add_argument("path")
    a.add_argument("--roadmap", default="ROADMAP.md")
    a.add_argument("--priority", type=int)
    a.add_argument("--account", default="auto")
    a.add_argument("--autorun", choices=["on", "off"], help="mark the project for autorun (default on for new projects)")
    se = sub.add_parser("sessions", help="past Claude sessions (JSON)")
    se.add_argument("path", nargs="?", help="project path; without it: a summary of every project")
    se.add_argument("--json", action="store_true")
    se.add_argument("--limit", type=int, default=10)
    se.add_argument("--preview", metavar="FILE", help="last messages of one transcript")
    se.add_argument("--recent", type=int, metavar="DAYS", help="project folders with sessions in the last DAYS days")
    se.add_argument("--harness", metavar="NAME", help="with PATH or --recent: sessions of this coding agent "
                    "(claude, agy) or of all of them (all); every row then names its `harness`")
    sub.add_parser("live-ids", help="running agent sessions on this machine: JSON {pid: {harness, session_id}}"
                   ).add_argument("--json", action="store_true")
    mv = sub.add_parser("move-session", help="move a past Claude session to another project folder")
    mv.add_argument("id")
    mv.add_argument("target", help="project folder the session moves to")
    mv.add_argument("--from", dest="source", help="old project folder (default: git root of the session's cwd)")
    mv.add_argument("--mkdir", action="store_true", help="create the target folder first")
    mv.add_argument("--git-init", action="store_true", help="with --mkdir: run git init in it")
    tr = sub.add_parser("transcript", help="a session as a compact conversation (JSON)")
    tr.add_argument("ref", help="session id or transcript file")
    tr.add_argument("--turns", type=int, default=30)
    tr.add_argument("--json", action="store_true")
    ib = sub.add_parser("inbox", help="sessions of the inbox folders (config `inbox`), JSON")
    ib.add_argument("--json", action="store_true")
    ex = sub.add_parser("export-session", help="a session's files as JSON on stdout (for import-session elsewhere)")
    ex.add_argument("id")
    ex.add_argument("--from", dest="source")
    im = sub.add_parser("import-session", help="write a session from export-session (stdin) into TARGET's project dir")
    im.add_argument("target")
    im.add_argument("--replace-if-prefix", action="store_true",
                    help="replace a session that exists here when the new file extends it (else keep it)")
    im.add_argument("--check", action="store_true", help="only check that TARGET exists here")
    pi = sub.add_parser("project-info", help="a project folder as JSON: size, git head, changes (for handoff)")
    pi.add_argument("path")
    pi.add_argument("--json", action="store_true")
    pi.add_argument("--base", metavar="SHA", help="also compare this commit of the other machine with HEAD")
    pi.add_argument("--hash", action="append", metavar="FILE", help="hash these files (relative) instead of the changed ones")
    sub.add_parser("pack-project", help="the project folder as tar.gz on stdout, without .venv, caches, secrets"
                   ).add_argument("path")
    sub.add_parser("unpack-project", help="extract a pack-project stream (stdin) into PATH, overwriting, deleting nothing"
                   ).add_argument("path")
    sub.add_parser("retire-session", help="move a session's files to moved-backups").add_argument("id")
    sub.add_parser("cswap").add_argument("argv", nargs=argparse.REMAINDER)
    sub.add_parser("add-account")
    for c in ("remove", "unblock", "log"):
        sub.add_parser(c).add_argument("name")
    an = sub.add_parser("answer", help="answer the BLOCKED question: keep the note for the next run, unblock, start a run")
    an.add_argument("name")
    an.add_argument("--note", required=True, help="the answer (put before the next run's prompt)")
    rn = sub.add_parser("run-now", help="start one run of a project now, in the background")
    rn.add_argument("name")
    rn.add_argument("--note", help="a one-off instruction for this run only (put before the prompt)")
    sw = sub.add_parser("show", help="the whole state of one project on this machine; without NAME: "
                        "show the window hub on the current workspace (start it if needed)")
    sw.add_argument("name", nargs="?")
    sub.add_parser("start", help="start the window hub hidden in special:perchd, unless it runs (Hyprland autostart)")
    sw.add_argument("--json", action="store_true")
    sub.add_parser("install-timer")
    sk = sub.add_parser("skill", help="install the perchd agent skill (SKILL.md) for Claude Code, or check it")
    sk.add_argument("action", nargs="?", choices=["install", "check"], default="check")
    sk.add_argument("--path", default="~/.claude/skills/perchd", help="folder for SKILL.md (default %(default)s)")
    sub.add_parser("config", help="print the commented example configuration").add_argument(
        "--example", action="store_true", required=True)
    sub.add_parser("migrate", help="move an old autorun config, state and systemd units to perchd (once)"
                   ).add_argument("--as", dest="as_", metavar="HOST", help="host name for the report")
    tui = sub.add_parser("tui")
    tui.add_argument("--popup", action="store_true",
                     help="for a popup key: q closes, Enter closes after acting")
    tui.add_argument("--client", choices=CLIENT_CHOICES,
                     help="which client Enter acts on (overrides hosts.toml `client`; popup alone means hc-tui)")
    tui.add_argument("--resident", action="store_true",
                     help="popup that stays running: q and Enter after acting hide it (herdr app peek)")
    tui.add_argument("--window", action="store_true",
                     help="resident in its own foot window: q and Enter after acting park it in special:perchd")
    tui.add_argument("--park", action="store_true", help=argparse.SUPPRESS)
    sub.add_parser("stop", help="end the resident hub (terminals labelled perchd.hub=1)")
    sr = sub.add_parser("stop-run", help="stop a running autorun run (its record says \"stopped by hand\")")
    sr.add_argument("name", nargs="?", help="the project whose run stops (needed when several are running)")
    args = ap.parse_args()
    if args.cmd is None:
        args.cmd = "tui"
    if args.cmd in ("start", "show") and not getattr(args, "name", None):
        from perchd import window

        sys.exit(window.client(args.cmd))
    if args.cmd == "tui" and args.window:
        from perchd import window

        if window.poke("show") is not None:  # one window hub at a time: show the running one
            return
    moved = core.migrate_home()
    for m in moved:  # stderr: stdout of --json commands stays clean
        print(f"perchd: moved {m}", file=sys.stderr)

    if args.cmd == "tick":
        core.tick(args.dry_run, args.project, ignore_window=bool(args.project) and not args.scheduled,
                  note=args.note or "", scheduled=args.scheduled, sync=args.sync or "", detach=not args.project)
    elif args.cmd == "status":
        s = core.status(args.as_)
        if args.json:
            print(json.dumps(s))
        else:
            print(f"{s['host']}: {s['decision']['reason']}")
            for r in s["runs"]:
                how = "" if "manual" not in r else " (by hand)" if r["manual"] else " (scheduled)"
                print(f"  running {r.get('project')} since {r.get('started', '?')}{how}")
            for p in s["projects"]:
                print(f"  {p['name']:20} {p['state']:10} {p['done']}/{p['total']} prio {p['priority']}"
                      + (f"  {p['sync']}" if p.get("sync") else "")
                      + (f"  last run: {core.end_reason(p['last_run'])}" if p.get("last_run") else ""))
    elif args.cmd == "version":
        print(version())
    elif args.cmd == "roots":
        from perchd import sessions

        print(json.dumps({p: sessions.git_root(p) if os.path.isdir(p) else p for p in args.paths}))
    elif args.cmd == "deploy":
        deploy(args.host, args.timer)
    elif args.cmd == "set":
        cmd_set(args)
    elif args.cmd == "add":
        cmd_add(args)
    elif args.cmd == "sessions":
        from perchd import harness, sessions

        if args.harness and args.harness != "all" and args.harness not in harness.HARNESSES:
            sys.exit(f"unknown harness {args.harness}; known: all, {', '.join(harness.HARNESSES)}")
        if args.preview:
            out = sessions.preview(args.preview)
        elif args.recent and args.harness:
            out = harness.recent(args.recent, args.harness)
        elif args.recent:
            out = sessions.recent(args.recent)
        elif args.path and args.harness:
            out = harness.list_sessions(args.path, args.limit, args.harness)
        elif args.path:
            out = sessions.list_sessions(args.path, args.limit)
        else:
            out = sessions.summary(core.load_config()["projects"])
        print(json.dumps(out) if args.json else json.dumps(out, indent=1))
    elif args.cmd == "live-ids":
        from perchd import harness

        print(json.dumps(harness.live_ids()))
    elif args.cmd == "move-session":
        from perchd import sessions

        try:
            if args.mkdir:
                t = Path(args.target).expanduser()
                t.mkdir(parents=True, exist_ok=True)
                if args.git_init and not (t / ".git").exists():
                    subprocess.run(["git", "init", "-q", str(t)], check=True)
            print(json.dumps(sessions.move(args.id, args.target, args.source)))
        except (ValueError, OSError, subprocess.CalledProcessError) as e:
            sys.exit(f"move-session: {e}")
    elif args.cmd in ("transcript", "inbox", "export-session", "import-session", "retire-session"):
        from perchd import sessions

        try:
            if args.cmd == "transcript":
                out = sessions.transcript(args.ref, args.turns)
            elif args.cmd == "inbox":
                out = sessions.inbox(core.load_config().get("inbox", core.DEFAULTS["inbox"]))
            elif args.cmd == "export-session":
                out = sessions.export(args.id, args.source)
            elif args.cmd == "retire-session":
                out = sessions.retire(args.id)
            elif args.check:
                if not Path(args.target).expanduser().is_dir():
                    sys.exit(f"folder {args.target} does not exist on this machine")
                out = {"ok": True}
            else:
                out = sessions.import_session(args.target, json.load(sys.stdin), args.replace_if_prefix)
        except FileNotFoundError as e:
            sys.exit(f"missing: {e}")
        except (ValueError, OSError, KeyError) as e:
            sys.exit(f"{args.cmd}: {e}")
        print(json.dumps(out))
    elif args.cmd in ("project-info", "pack-project", "unpack-project"):
        from perchd import handoff

        try:
            if args.cmd == "project-info":
                print(json.dumps(handoff.info(args.path, args.base, args.hash)))
            elif args.cmd == "pack-project":
                handoff.pack(args.path, sys.stdout.buffer)
            else:
                print(json.dumps({"files": handoff.unpack(args.path, sys.stdin.buffer)}))
        except (ValueError, OSError, tarfile.TarError) as e:
            sys.exit(f"{args.cmd}: {e}")
    elif args.cmd == "cswap":
        cmd_cswap(core.load_config(), args.argv)
    elif args.cmd == "add-account":
        add_account(core.load_config())
    elif args.cmd == "remove":
        cfg = core.load_config()
        cfg["projects"].pop(args.name, None)
        core.save_config(cfg)
        core.take_note(args.name)
    elif args.cmd == "unblock":
        core.unblock(args.name)
    elif args.cmd == "answer":
        cmd_answer(args.name, args.note)
    elif args.cmd == "run-now":
        run_now(args.name, args.note)
    elif args.cmd == "show":
        cmd_show(args.name, args.json)
    elif args.cmd == "log":
        cmd_log(args.name)
    elif args.cmd == "install-timer":
        install_timer()
    elif args.cmd == "skill":
        if args.action == "install":
            print(f"wrote {skill_install(args.path)}")
        else:
            print(skill_check(args.path))
    elif args.cmd == "config":
        from perchd import examples

        print(examples.CONFIG + "\n" + examples.HOSTS, end="")
    elif args.cmd == "migrate":
        lines = [f"moved {m}" for m in moved] + migrate_units()
        who = args.as_ or "this machine"
        print("\n".join(f"{who}: {x}" for x in lines) if lines else f"{who}: nothing to migrate")
    elif args.cmd == "tui":
        from perchd.tui import run

        run(popup=args.popup, client=args.client, resident=args.resident, window=args.window, park=args.park)
    elif args.cmd == "stop-run":
        try:
            print(core.stop_run(args.name))
        except ValueError as e:
            sys.exit(str(e))
    elif args.cmd == "stop":
        cmd_stop()
