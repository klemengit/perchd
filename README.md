# autorun

autorun runs unattended Claude Code sessions on several projects and keeps the
use of each subscription account under a daily cap. It uses
cswap (claude-swap) for the accounts. Each server runs
one autorun agent from a systemd timer. The laptop runs the hub (`autorun tui`): it
shows the project folders on every machine, their live and past Claude sessions,
and opens them in hc-tui (or attaches through hc, the herdr-core CLI).

## Install on a server

From the laptop, with the host's ssh name:

```bash
autorun deploy work           # uv build here, scp the wheel, uv tool install --force there
autorun deploy work --timer   # the same, and `autorun install-timer` there (tick every 15 min)
```

`deploy` prints the autorun version on both ends. The host needs uv in
`~/.local/bin` and `loginctl enable-linger $USER`, so the timer runs while you
are logged out. By hand on the server: `uv tool install /path/to/agent-projects`,
then `autorun install-timer`.

You must install and log in to cswap and claude on the server first (see
"Accounts" below).

Every tick samples usage. Inside the run window (default 17:00 to 07:00), each
tick starts at most one run. A run does the next unchecked `- [ ]` item of the
project's roadmap. When a project needs a decision from you, the session writes
the reason to `<project>/.autorun/BLOCKED`.

Config: `~/.config/autorun/config.toml`. State and logs:
`~/.local/state/autorun/`. Set `AUTORUN_HOME` to move both, for tests.

All days and clock times use one time zone on every host, config `timezone`
(default `Europe/Ljubljana`): the run window, "today", the daily caps and the
budget days. A server in UTC therefore keeps the same days as the laptop.
Times in the status JSON are ISO times with their offset.

A host is named by its hosts.toml / ssh name, never by `hostname` (two
containers can print the same one): the hub runs `autorun status --as NAME`;
without `--as`, config `host_name` is used, else `local`.

## Caps

Accounts are named by email in caps, project pins, usage samples and runs,
because cswap numbers differ per machine (account 3 on the laptop can be 5 on
a server). The local cswap number is looked up only when `cswap run` starts.
A project pinned to an account that is not on its machine waits with the
reason "account X not on this machine". Caps and pins that an older version
saved by number are rewritten to emails at the next run (with that machine's
numbering). Commands accept an email or a local cswap number.

- `daily_cap_pct` is the default cap per account and day, in % of that account's
  weekly quota.
- To set a cap for one account on one weekday:
  `autorun set cap you@example.com Sat 12`. To remove it: `autorun set cap you@example.com Sat default`.
- Every machine reads the same account-wide usage from cswap. Therefore set caps
  and window settings on all hosts. The TUI does this for you.
- To pin a project to one account: `autorun set project myproj account you@example.com`.
  The default is `"auto"`.

## Projects and autorun projects

A project is a folder on one machine: the git root of a terminal's working
directory, or the directory itself when it is not in a git repository. The
working directory is the terminal's `claude.cwd` label, else the cwd of its
foreground program, else the cwd the terminal started in; a Claude session
started from another folder's terminal belongs to its own folder. Live
terminals are grouped by folder, whatever hc-tui space they are in. The home
screen lists:

- folders with live terminals,
- folders with interactive Claude sessions in the last 14 days (from
  `autorun sessions --recent 14` on each host in `hosts.toml`; `claude -p`
  runs and folders under `/tmp` are left out),
- remembered folders seen in the last 14 days.

The hub remembers folders in `hub.json` in the state dir (machine, path, last
seen, last session, last hc-tui space). `x` forgets a closed folder until it
has a newer session; `H` shows the older and forgotten folders too. A home
directory is shown as `~ (home)`, and only when a Claude session runs or ran
there (shells start in `~`, so it is hidden otherwise). An older `hub.json`
with space entries is converted to folder entries at the first start; notes
are kept.

Autorun is off for every folder. `m` marks a folder for autorun: the hub adds
an autorun project with the folder's name and path on its machine
(`autorun add NAME PATH --autorun on --priority 50 --account auto`), and `m`
again unmarks it (`autorun set project NAME marked false`): it never runs, but
its settings stay, and the next `m` restores them. Each machine's `config.toml` is the
only list of its autorun projects; the hub matches them to folders by machine
and path. The priority and autorun columns show only for marked folders.

## Laptop: hosts.toml

`~/.config/autorun/hosts.toml`:

```toml
hosts = ["local", "server1", "server2"]   # "local" = run autorun here without SSH
remote_cmd = "~/.local/bin/autorun"       # optional
hc_cmd = "hc"                             # optional: the hc (herdr-core) command
```

Start the hub with `autorun tui` in any terminal, or as an hc-tui popup (see
below). It uses SSH ControlMaster, so refreshes are fast after the first
connection. The first screen comes from a cache (`tui_cache.json`), then hc
and each host are read in the background, in parallel. A host that does not
answer gets one dim line under the accounts ("work2: autorun not installed —
run autorun deploy work2", or "unreachable"). The accounts at the top are
merged over all hosts by email, so each account shows once.

Live terminals come from one `hc connect` session on the laptop
(`terminal.list`, plus the `hc-tui` and `herdr-app` documents):
the hc core (the one hc-tui shows) lists the terminals of all its machines. A
live session is a terminal with an agent status. The git root of a path is
found on the path's own machine: on this machine directly, on a remote one with
one batched `autorun roots --json PATH...` call (cached per machine and path).
Remembered folders that turn out to sit inside a git root are merged into it.
A session that is live anywhere is never resumed a second time: Enter on it
focuses its terminal. A local terminal has an address like `t7`, a remote one `work/t7`. The part
before the slash is the hc machine name. Past sessions, moves and autorun of a
folder need its machine in `hosts.toml` under the same name. A live session and its
transcript are the same row when the terminal's `claude.session` label is the
transcript's session id.

| hc status | hub shows |
|---|---|
| working | working |
| blocked, error | waiting (a question or approval screen) |
| done, ready, finished, idle | idle (turn finished) |

## Past sessions and tokens

`autorun sessions --json PATH` lists the last 10 Claude Code sessions of a
directory on this machine; `autorun sessions --json` gives tokens today per
project. The hub calls these on each host over SSH. The command reads the
transcripts in `~/.claude/projects/` and in the cswap session profiles
(`~/.local/share/claude-swap/sessions/*/projects/`) and caches the result per
file by size and modification time.

Tokens = input + output + cache creation tokens of each API reply. Cache reads
are shown separately in the preview, because they are cheap and would hide the
real use. Claude Code writes one transcript line per content block, so a reply
with the same message id is counted once.

## Opening sessions

When hc-tui runs (or the hub runs with `--popup`), Enter acts on hc-tui's view:

| Selected | hc-tui shows |
|---|---|
| live session | that terminal: its space, its tab, the pane focused |
| past session, `n` | COMMAND in a new tab of the space that holds most of the folder's live terminals |
| same, no live terminal in the folder | a new tab of the space the folder last opened in, if that space is still open |
| same, that space is closed too | a new space named after the folder |

The hub writes the `hc-tui` layout document the way hc-tui writes it (same
fields, a versioned write retried up to 8 times on a conflict, every other
field kept); hc-tui follows the new focus. A new terminal gets the labels
`herdr.space`, `herdr.tab` (a new random id) and `herdr.seen=0`. Before each
write the document is saved to `hc-doc-backups/` in the state dir (the last 20
are kept).

Without hc-tui, Enter on a live session runs `hc attach ADDRESS` in the hub's
terminal; the hub's screen is suspended and `ctrl+\` returns to it. A past
session and `n` start a new terminal with `hc run --bg --json --no-parent
--outlive-parent --cwd PATH [--on MACHINE] -- COMMAND` and attach to it.
COMMAND is one of:

| Case | Command |
|---|---|
| transcript is in the cswap profile of account N | `cswap run N --share-history -- --resume ID` |
| project account is EMAIL | `cswap run N --share-history -- --resume ID`, N = EMAIL's number on that machine |
| project account is auto | `claude --resume ID` |

cswap keeps a separate history per account. `--share-history` links the
profile to `~/.claude/projects` (after it moves the profile's own transcripts
there), so the session is found whichever account wrote it. Autorun's own runs
use no `--share-history`; their transcripts stay in the profile and the hub
reads them there.

## Hub keys

The same key does the same thing on every screen. Lists use vim keys: j / k
(or ↓ / ↑) move, l (or → or Enter) opens, h (or ← or Backspace) goes back; h
does nothing on the home screen. Letters typed into a text field, form or
filter always type. q closes the hub from any screen, also from a dialog or
form; in a text field it types a q, so press Esc first. Esc only cancels (a
text field, the filter, a form, a dialog); with nothing to cancel it does
nothing and does not go back.

The key bar shows only the keys that apply to the selected row: the autorun
keys (- +, space, r, e, u, A, L) appear when the row's folder is marked for
autorun, u only when the project is blocked, K only on a live idle session,
N and M only on a session row, H only when something is hidden. A key that
does not apply does nothing or shows a short notice. Easy-to-undo actions
(forget, unmark) have no confirm, only a notice: unmark (m) turns autorun off
and keeps the project's settings in the host config (`marked = false`), so m
again restores them. Kill, move and copying credentials ask an inline
question in the key bar: y yes · n (or Esc) no.

| Projects (home) | |
|---|---|
| l, →, Enter | open the folder |
| / | filter by name or path (Esc clears it) |
| o | only closed folders (no live terminal) / all; combines with / |
| 0 / 1-9 | all machines / only the n-th machine in hosts.toml (again: all); `@name` in the filter does the same |
| m | mark for autorun (or unmark) |
| x | forget a closed folder |
| H | show or hide older and forgotten folders |
| - / + (or =) | autorun priority -5 / +5 |
| r | autorun: run now (ignores the run window, not the cap) |
| space / u / e / A / L | pause / unblock / edit / change account / last run output |
| b / c | budget screen / cswap accounts screen |
| p / s | pause everything / settings (all hosts) |
| R / q | refresh / close the hub |

| Project (one folder) | |
|---|---|
| l, →, Enter | open the selected session (see Opening sessions) |
| h, ← | back to the home screen |
| n | new Claude session in the folder |
| K | end an idle live session (after y); refused while it works |
| N | a one-line note on the session, shown dim after its title |
| M | move the session to another folder on the same machine (see below) |
| m, r, - / +, space, u, e, L | same as on the home screen (autorun keys need m) |

Notes are stored in `hub.json`, keyed by the Claude session id.

`M` opens a list of the machine's folders (type to filter, or type a path that
starts with `/` or `~`; ↑ / ↓ choose, or Tab to the list for j / k / l / h). After y, the hub runs `autorun move-session ID TARGET
--from FOLDER` on the folder's host (over SSH for another machine). The command:

1. copies `ID.jsonl` and its `ID/` folder (subagents, tool results) to
   `state/moved-backups/`,
2. moves them to the directory Claude Code uses for TARGET, in the same place
   (`~/.claude/projects/` or the same cswap profile),
3. changes every `cwd` field at or below FOLDER to the same place below TARGET.

Claude Code keeps no session index: `claude --resume ID` looks for `ID.jsonl`
in the directory of the current folder and then in all project directories,
so the moved file is all it needs. A live session moves only when it is idle:
the hub ends it, moves it, and resumes it in TARGET (see Opening sessions); it
refuses while the session works.

### As an hc-tui popup

`autorun tui --popup` is for an hc-tui popup key. q closes the hub from any
screen (in a text field press Esc first), Esc only cancels, Backspace (or h,
←) goes back one screen, and a successful Enter closes the hub, so hc-tui shows the
session at once. Quitting kills the hub's hc and SSH calls and does not wait
for them. Add to `~/.config/herdr/config.toml`:

```toml
[[keys.command]]
key = "prefix+a"
type = "popup"
command = "autorun tui --popup"
description = "autorun hub"
machine = "local"
width = "90%"
height = "90%"
```

To remove an autorun project by hand: `autorun remove NAME` on its machine.

On the budget screen, j / k (↓ / ↑) select a day, - and + (or =) change its cap by 1 %, and
Tab moves to the next account. On the accounts screen, `n` sets an alias, `x`
enables or disables an account, `+` adds an account, and `C` copies all
accounts to another host.

## Accounts

To add an account, the accounts screen (`+`) or `autorun add-account` runs
`claude auth login`, then `cswap add`. You log in to the new account in the
terminal; on a server this goes through `ssh -t`.

Do not use `cswap add-token` with a `claude setup-token` token. These tokens only
have the inference scope, so cswap cannot read their usage %, and the daily cap
cannot work.

`C` copies the accounts with `cswap export -` piped to `cswap import -` on the
target host. This copies the login credentials. Accounts that already exist on
the target are kept.

hc writes (focus, new terminals, kills), run and attach calls, with their
answers, are logged to `hc.log` in the state dir.
