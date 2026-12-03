---
name: perchd
description: Use perchd to see and act on Claude Code projects and sessions across several machines. Use it for an overview of project folders and their live or past sessions on every machine, to find, resume or move a session (also to another machine), to check subscription usage, autorun allowances and cswap accounts, to schedule unattended "autorun" runs of a project, and to set up perchd on a new machine.
---

# perchd

perchd lists the project folders on every machine (the laptop and servers
reached over ssh), their live and past Claude Code sessions, and the usage of
each subscription account. Its "autorun" feature runs unattended Claude Code
sessions on marked projects from a systemd timer, under an allowance per
day of each account's own week, counted from that account's weekly reset
(`allowance_curve`, default `[5, 5, 5, 5, 5, 25, 50]`). The allowances add up
(5, 10, ... 100% by day 7) and are compared with the account's total 7-day
usage, the person's own sessions included, so autorun uses mainly what is left
in the last two days before the reset. Accounts are managed with cswap (claude-swap); terminals with hc (the
herdr-core CLI). The person uses the hub (`perchd`); agents use the CLI.

Run a command on another machine with `ssh HOST ~/.local/bin/perchd ARGS`.
Every command below works the same there.

## Rules for agents

- Use the CLI with `--json`. Do not start or scrape the TUI.
- Never resume a session that is live. Check first: `hc ls` (a terminal with
  the label `claude.session=ID` is live), or ask the person.
- Never raise a cap, unmark a project or change its account or priority
  unless the person asks for exactly that.
- Never run `cswap switch` (it changes the account of every running session).
  `perchd cswap` passes only list, alias, enable, disable, export and import.
- Do not move a transcript by hand: use `perchd move-session` (it keeps a backup
  in the state folder `moved-backups/` and rewrites the `cwd` fields).
- `perchd run-now`, `perchd tick` and `perchd deploy` cost tokens or change
  other machines: run them only when asked.

## Commands

Paths below are examples. Times are ISO 8601 with offset, in the configured
time zone. Tokens = input + output + cache creation tokens.

`perchd status --json`: this machine's config, accounts, marked projects and
the scheduler's next decision.

```json
{"host": "server1", "now": "2026-12-02T09:15:00+01:00", "timer": true,
 "config": {"start_time": "17:00", "end_time": "07:00", "allowance_curve": [5, 5, 5, 5, 5, 25, 50], "timezone": "Europe/Berlin"},
 "window": {"inside": false, "opens_in_min": 465},
 "accounts": [{"number": "1", "email": "alice@example.com", "h5": 12, "d7": 24, "spend_today": 0.5, "day_index": 6, "cap": 25.0, "allowed": 50.0,
               "eligible": false, "reason": "outside the run window"}],
 "projects": [{"name": "myproject", "path": "/home/user/projects/myproject", "state": "ready",
               "priority": 50, "account": "auto", "marked": true, "blocked": null, "done": 3, "total": 9}],
 "running": null, "decision": {"project": null, "reason": "outside the run window"},
 "budget": [...], "samples": [...]}
```

`perchd sessions PATH --json [--limit N]`: past sessions of one folder, newest first.

```json
[{"id": "0b4c...-uuid", "file": "/home/user/.claude/projects/-home-user-projects-myproject/0b4c....jsonl",
  "title": "Fix the parser", "prompt": "the parser fails on empty lines", "last_activity": "2026-12-01T18:02:11+01:00",
  "tokens": 182000, "cache_read": 2400000, "tokens_today": 0, "messages": 14, "account": null, "profile_account": null}]
```

`profile_account` is set when the transcript lives in a cswap profile: resume
it with `cswap run N --share-history -- --resume ID`, else `claude --resume ID`.

`perchd sessions --json`: tokens today per marked project.

```json
{"myproject": {"tokens_today": 51000, "sessions": 12, "last_activity": "2026-12-02T08:40:00+01:00"}}
```

`perchd sessions --recent DAYS --json`: folders with interactive sessions in the last DAYS days.

```json
[{"path": "/home/user/projects/myproject", "last_activity": "2026-12-02T08:40:00+01:00", "sessions": 3}]
```

`perchd transcript ID --json [--turns 30]`: a session as a short conversation
(prompts, the first lines of each reply, one line of tool use per turn).

```json
{"id": "0b4c...", "file": "...", "items": [{"k": "user", "t": "the parser fails on empty lines"},
  {"k": "tools", "t": "ran 2 commands · edited 1 file"}, {"k": "ai", "t": "Fixed: ...", "cut": true}]}
```

`perchd inbox --json`: sessions started in the inbox folders (config `inbox`),
with a suggested project root when most of the work happened elsewhere.

```json
{"folders": ["/home/user/assistant"], "sessions": [{"id": "...", "file": "...", "inbox": "/home/user/assistant",
  "cwd": "/home/user/assistant", "title": "Printer shelf", "prompt": "...", "last_activity": "...",
  "tokens": 9000, "account": null, "profile_account": null, "suggest": "/home/user/projects/printer-shelf"}]}
```

`perchd roots PATH... --json`: the git root of each path (the path itself when none).

```json
{"/home/user/projects/myproject/src": "/home/user/projects/myproject"}
```

`perchd move-session ID TARGET [--from FOLDER] [--mkdir [--git-init]]`: move a
past session to another folder on the same machine.

```json
{"id": "...", "profile_account": null, "from": "...", "to": "...", "old_root": "/home/user/assistant",
 "new_root": "/home/user/projects/printer-shelf", "rewritten": 41, "backup": "..."}
```

To another machine: `perchd export-session ID` on the source (JSON with the
files base64-encoded), piped into `perchd import-session TARGET` on the target
(`--check` only tests that TARGET exists; exit code 1 with "missing: ..." when
not), then `perchd retire-session ID` on the source (moves the files to
`moved-backups/`).

```json
{"id": "...", "to": "/home/user/.claude/projects/-home-user-projects-x/ID.jsonl", "new_root": "/home/user/projects/x",
 "rewritten": 41, "was_profile": null}
```

Autorun (scheduling of marked projects), on the project's machine:

| Command | Does |
|---|---|
| `perchd add NAME PATH [--roadmap ROADMAP.md] [--priority 50] [--account auto\|EMAIL] [--autorun on\|off]` | mark a folder for autorun |
| `perchd set project NAME KEY VALUE` | change one project setting (VALUE is TOML: `60`, `true`, `"auto"`) |
| `perchd set KEY VALUE` | change a machine setting, e.g. `set paused true` |
| `perchd set cap EMAIL DAY PCT\|default` | allowance of one account on Day 1..7 of its week (from its weekly reset) |
| `perchd set allowance_curve '[5,5,5,5,5,25,50]'` | allowance per day of the week for all accounts |
| `perchd remove NAME` | forget a marked project |
| `perchd unblock NAME` | delete the project's `.perchd/BLOCKED` and its "needs sync" mark |
| `perchd run-now NAME` | start one run now (ignores the window, not the allowance) |
| `perchd log NAME` | output of the last run |
| `perchd tick [--dry-run]` | what the timer runs; `--dry-run` prints the decision only |

A run finds the project's plan (CLAUDE.md, AGENTS.md, AUTORUN.md, a roadmap,
issues, OpenSpec), works through it step by step, commits locally and never
pushes. A watchdog stops it when the account's 7-day % reaches `allowed`, at a
5h/7d limit, at the window end (not for run-now) or at the weekly reset; the
run record's `stopped` gives the reason (`manual` says if it was run-now).
`status --json` shows `running.limits` and the commits of a running run. When it needs a decision it writes the reason to
`.perchd/BLOCKED` and the project waits until unblocked.
Before a run perchd fetches and fast-forwards the git copy. With uncommitted
changes, or local and origin commits both new, the project is not run: state
"needs sync" (reason in `status --json` as `sync`); sync it by hand, the next
tick clears the mark. Every prompt ends with a rule to skip work that others
already took (remote branch, pull request, assignee, recent commits).

Other commands: `perchd version`, `perchd config --example` (commented example
configuration), `perchd migrate` (moves an old autorun setup), `perchd skill
install [--path DIR]`, `perchd cswap list --json`, `perchd add-account`
(interactive login), `perchd [--popup] [--resident]` (the hub, for people),
`perchd stop` (ends the resident hub).

## Set up a new machine

1. On the new machine: install uv, Claude Code and cswap; log in to each
   subscription account and add it with `cswap add` (or, from the hub's
   accounts screen, `C` copies the accounts from another machine).
2. Make the machine reachable as an hc machine (`hc machine ls` on the
   laptop shows it) and by ssh under the same name.
3. On the laptop, in the perchd source checkout: `perchd deploy HOST --timer`.
   It builds a wheel, installs it there with `uv tool install`, migrates an
   old autorun setup and enables the timer (every 15 minutes). On a server
   also run `loginctl enable-linger $USER` there once.
4. On the new machine, set at least `timezone` in
   `~/.config/perchd/config.toml` (see `perchd config --example`).
5. On the laptop, add HOST to `hosts` in `~/.config/perchd/hosts.toml`.
6. Check: `ssh HOST ~/.local/bin/perchd status --json` answers, and the hub
   shows the machine without an error line.

## Set up the hub key

Herdr app (Alt+P shows one resident hub, see `contrib/herdr-app-mod/README.md`
in the perchd source checkout):

1. Copy `contrib/herdr-app-mod/perchd/` to `~/.config/herdr-app/mods/perchd/`
   (back up an existing copy first).
2. Back up `~/.config/herdr-app/keys.json`. Check that `alt-p` is not bound in
   it; if it is, ask the person before replacing it. Add
   `"alt-p": "mod.open:perchd"` to its `"global"` section and keep every other
   key.
3. Check: `herdr-app check ~/.config/herdr-app/mods/perchd` passes,
   `herdr-app status` shows `"errors": []`, and there is no `*.error` file in
   `~/.config/herdr-app/`.
4. Do not run `herdr-app do` (or `mod.open`) to test: it changes the person's
   window. Ask the person to press Alt+P.

The mod runs `perchd --popup --resident --client herdr-app` once in a terminal
labelled `perchd.hub=1`. q and Enter after a jump hide it; `perchd stop` ends it.

hc-tui: a one-shot popup key in `~/.config/herdr/config.toml`
(`[[keys.command]]` with `type = "popup"`, `command = "perchd --popup"`,
`machine = "local"`; see `docs/reference.md`). Back the file up first and
change only that key block. Do not use `persistent = true` for perchd.

Enter acts on the client named by `client` in `hosts.toml` (`auto`, `hc-tui`,
`herdr-app`, `attach`); `--client` overrides it for one run. `--popup` alone
means hc-tui.

## Files

- `~/.config/perchd/config.toml`: per-machine settings and marked projects.
- `~/.config/perchd/hosts.toml`: the hub's settings (machines, commands).
- `~/.local/state/perchd/`: usage samples, runs, caches, `hub.json` (notes,
  remembered folders), `moved-backups/`.
- `PERCHD_HOME=DIR` moves both to `DIR/config` and `DIR/state` (for tests).
