"""Command-line interface for autorun."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from autorun import core

UNIT = """[Unit]
Description=autorun tick

[Service]
Type=oneshot
ExecStart={exe} tick
"""
TIMER = """[Unit]
Description=autorun tick every 15 minutes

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
        if a[2] not in core.DAYS:
            sys.exit(f"day must be one of {' '.join(core.DAYS)}")
        a = [a[0], account_email(cfg, a[1]), a[2], a[3]]
        caps = cfg.setdefault("caps", {}).setdefault(a[1], {})
        if a[3] == "default":
            caps.pop(a[2], None)
            if not caps:
                cfg["caps"].pop(a[1])
        else:
            caps[a[2]] = float(a[3])
    elif a[0] == "project" and len(a) == 4:
        if a[1] not in cfg["projects"]:
            sys.exit(f"unknown project {a[1]}")
        v = core.parse_value(a[3])
        cfg["projects"][a[1]][a[2]] = account_email(cfg, str(v)) if a[2] == "account" else v
    elif len(a) == 2:
        cfg[a[0]] = core.parse_value(a[1])
    else:
        sys.exit("usage: set KEY VALUE | set project NAME KEY VALUE | set cap ACCOUNT DAY PCT")
    core.save_config(cfg)


def cmd_log(name):
    """Print the result text (or raw output) of the last run of a project."""
    rs = core.runs(name)
    if not rs:
        sys.exit(f"no runs for {name}")
    p = Path(rs[-1]["log"])
    text = p.read_text() if p.exists() else ""
    res = core._parse_result(text)
    print(f"{rs[-1]['start']}  exit {rs[-1]['exit']}  account {rs[-1]['account']}\n")
    print(res.get("result") or text or "(empty output)")
    err = p.with_suffix(".err")
    if err.exists() and err.read_text().strip():
        print("\n--- stderr ---\n" + err.read_text())


CSWAP_ALLOWED = {"list", "alias", "enable", "disable", "export", "import"}


def cmd_cswap(cfg, argv):
    """Pass a whitelisted command through to cswap and drop the usage cache."""
    if not argv or argv[0] not in CSWAP_ALLOWED:
        sys.exit(f"allowed cswap commands: {', '.join(sorted(CSWAP_ALLOWED))}")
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
    if subprocess.run(["claude", "auth", "login", "--claudeai"]).returncode != 0:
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
        new["enabled"] = args.autorun == "on"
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


def version():
    from importlib.metadata import version as v
    return v("autorun")


def deploy(host, timer=False):
    """Build a wheel from this checkout, copy it to `host` and install it there with `uv tool install`.

    Only ssh and scp are used; the host needs uv in ~/.local/bin. With
    `timer`, `autorun install-timer` runs there too.
    """
    root = Path(__file__).resolve().parents[2]
    if not (root / "pyproject.toml").exists():
        sys.exit("deploy needs the autorun source checkout (pyproject.toml not found)")
    out = Path(tempfile.mkdtemp(prefix="autorun-wheel-"))
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(out), str(root)], check=True,
                   stdout=subprocess.DEVNULL)
    whl = next(out.glob("*.whl"))
    print(f"local:  autorun {version()} -> {whl.name}", flush=True)
    remote = f"/tmp/{whl.name}"
    subprocess.run(["scp", "-q", str(whl), f"{host}:{remote}"], check=True)
    cmd = (f"$HOME/.local/bin/uv tool install --force --quiet {remote} && rm -f {remote}"
           f" && echo \"{host}: autorun $($HOME/.local/bin/autorun version)\"")
    if timer:
        cmd += " && $HOME/.local/bin/autorun install-timer"
    r = subprocess.run(["ssh", host, cmd])
    shutil.rmtree(out, ignore_errors=True)
    if r.returncode:
        sys.exit(f"deploy to {host} failed (exit {r.returncode})")
    print(f"{host}: timer: {timer_state(host)}")


def timer_state(host):
    """The autorun timer on `host` as systemd reports it: 'enabled, next tick 09:15', 'disabled', 'not installed'."""
    q = ("systemctl --user is-enabled autorun.timer 2>/dev/null; echo; "
         "t=$(systemctl --user show autorun.timer -p NextElapseUSecRealtime --value 2>/dev/null); "
         "[ -n \"$t\" ] && date -d \"$t\" +@%s 2>/dev/null")
    r = subprocess.run(["ssh", host, q], capture_output=True, text=True)
    lines = [x.strip() for x in r.stdout.splitlines()]
    state = lines[0] if lines and lines[0] else "not-found"
    nxt = next((x for x in lines[1:] if x), "")
    if state in ("not-found", ""):
        return f"not installed (runs only with run-now; autorun deploy {host} --timer adds it)"
    if state != "enabled":
        return f"{state} (autorun deploy {host} --timer enables it)"
    if nxt.startswith("@"):
        from datetime import datetime

        t = datetime.fromtimestamp(int(nxt[1:]), core.zone(core.load_config()))
        return f"enabled, next tick {t:%H:%M}"
    return f"enabled, next tick {nxt or 'unknown'}"


def install_timer():
    """Write and enable the systemd user service and timer."""
    exe = shutil.which("autorun") or f"{sys.executable} -m autorun"
    d = Path.home() / ".config/systemd/user"
    d.mkdir(parents=True, exist_ok=True)
    (d / "autorun.service").write_text(UNIT.format(exe=exe))
    (d / "autorun.timer").write_text(TIMER)
    subprocess.run(["systemctl", "--user", "daemon-reload"])
    subprocess.run(["systemctl", "--user", "enable", "--now", "autorun.timer"])
    print("Timer enabled. On a server also run: loginctl enable-linger $USER")


def main():
    """Parse arguments and dispatch."""
    ap = argparse.ArgumentParser(prog="autorun")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tick")
    t.add_argument("--dry-run", action="store_true")
    t.add_argument("--project", help=argparse.SUPPRESS)
    st = sub.add_parser("status")
    st.add_argument("--json", action="store_true")
    st.add_argument("--as", dest="as_", metavar="HOST", help="the name the caller uses for this machine")
    sub.add_parser("version")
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
    a.add_argument("--autorun", choices=["on", "off"], help="schedule the project (default on for new projects)")
    se = sub.add_parser("sessions", help="past Claude sessions (JSON)")
    se.add_argument("path", nargs="?", help="project path; without it: a summary of every project")
    se.add_argument("--json", action="store_true")
    se.add_argument("--limit", type=int, default=10)
    se.add_argument("--preview", metavar="FILE", help="last messages of one transcript")
    se.add_argument("--recent", type=int, metavar="DAYS", help="project folders with sessions in the last DAYS days")
    mv = sub.add_parser("move-session", help="move a past Claude session to another project folder")
    mv.add_argument("id")
    mv.add_argument("target", help="project folder the session moves to")
    mv.add_argument("--from", dest="source", help="old project folder (default: git root of the session's cwd)")
    sub.add_parser("cswap").add_argument("argv", nargs=argparse.REMAINDER)
    sub.add_parser("add-account")
    for c in ("remove", "unblock", "run-now", "log"):
        sub.add_parser(c).add_argument("name")
    sub.add_parser("install-timer")
    sub.add_parser("tui").add_argument("--popup", action="store_true",
                                       help="for an hc-tui popup key: Esc/q close, Enter closes after acting")
    args = ap.parse_args()

    if args.cmd == "tick":
        core.tick(args.dry_run, args.project, ignore_window=bool(args.project))
    elif args.cmd == "status":
        s = core.status(args.as_)
        if args.json:
            print(json.dumps(s))
        else:
            print(f"{s['host']}: {s['decision']['reason']}")
            for p in s["projects"]:
                print(f"  {p['name']:20} {p['state']:8} {p['done']}/{p['total']} prio {p['priority']}")
    elif args.cmd == "version":
        print(version())
    elif args.cmd == "roots":
        from autorun import sessions

        print(json.dumps({p: sessions.git_root(p) if os.path.isdir(p) else p for p in args.paths}))
    elif args.cmd == "deploy":
        deploy(args.host, args.timer)
    elif args.cmd == "set":
        cmd_set(args)
    elif args.cmd == "add":
        cmd_add(args)
    elif args.cmd == "sessions":
        from autorun import sessions

        if args.preview:
            out = sessions.preview(args.preview)
        elif args.recent:
            out = sessions.recent(args.recent)
        elif args.path:
            out = sessions.list_sessions(args.path, args.limit)
        else:
            out = sessions.summary(core.load_config()["projects"])
        print(json.dumps(out) if args.json else json.dumps(out, indent=1))
    elif args.cmd == "move-session":
        from autorun import sessions

        try:
            print(json.dumps(sessions.move(args.id, args.target, args.source)))
        except (ValueError, OSError) as e:
            sys.exit(f"move-session: {e}")
    elif args.cmd == "cswap":
        cmd_cswap(core.load_config(), args.argv)
    elif args.cmd == "add-account":
        add_account(core.load_config())
    elif args.cmd == "remove":
        cfg = core.load_config()
        cfg["projects"].pop(args.name, None)
        core.save_config(cfg)
    elif args.cmd == "unblock":
        p = core.load_config()["projects"][args.name]
        (Path(p["path"]) / ".autorun/BLOCKED").unlink(missing_ok=True)
    elif args.cmd == "run-now":
        subprocess.Popen([sys.executable, "-m", "autorun", "tick", "--project", args.name],
                         start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"started {args.name} in background")
    elif args.cmd == "log":
        cmd_log(args.name)
    elif args.cmd == "install-timer":
        install_timer()
    elif args.cmd == "tui":
        from autorun.tui import run

        run(popup=args.popup)
