# perchd reference

The [README](../README.md) gives an overview. This page is the full manual:
how the hub finds folders and sessions, every key, the inbox, moving
sessions, autorun and its caps, and every setting.

## Contents

- [Projects and folders](#projects-and-folders)
- [Live sessions and machines](#live-sessions-and-machines)
- [Past sessions and tokens](#past-sessions-and-tokens)
- [Opening sessions](#opening-sessions)
- [Hub keys](#hub-keys)
- [Inbox](#inbox)
- [Moving sessions](#moving-sessions)
- [Other coding agents](#other-coding-agents)
- [As an hc-tui popup](#as-an-hc-tui-popup)
- [Hyprland window](#hyprland-window)
- [Autorun](#autorun)
- [Caps](#caps)
- [Accounts](#accounts)
- [Install on a server](#install-on-a-server)
- [Configuration](#configuration)
- [Agent skill](#agent-skill)
- [Upgrading from autorun](#upgrading-from-autorun)

## Projects and folders

A project is a folder on one machine: the git root of a terminal's working
directory, or the directory itself when it is not in a git repository. The
working directory is the terminal's `claude.cwd` label, else the cwd of its
foreground program, else the cwd the terminal started in; a Claude session
started from another folder's terminal belongs to its own folder. Live
terminals are grouped by folder, whatever hc-tui space they are in. The home
screen lists:

- folders with live terminals, and folders where an autorun run is working (live column `● autorun`, a working session; the
  project screen lists the run as a top row with its conversation, and Enter on it does not resume it),
- folders with interactive Claude sessions in the last 14 days (hosts.toml `recent_days`) (from
  `perchd sessions --recent 14` on each host in `hosts.toml`; `claude -p`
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
(`perchd add NAME PATH --autorun on --priority 50 --account auto`), and `m`
again unmarks it (`perchd set project NAME marked false`): the timer never runs
it, but `r` (or `perchd run-now`) still does. Space pauses a marked project.
Its settings stay, and the next `m` restores them. Each machine's `config.toml` is the
only list of its autorun projects; the hub matches them to folders by machine
and path. The priority and autorun columns show only for marked folders.

## Live sessions and machines

`~/.config/perchd/hosts.toml`:

```toml
hosts = ["local", "server1", "server2"]   # "local" = run perchd here without SSH
remote_cmd = "~/.local/bin/perchd"        # optional
hc_cmd = "hc"                             # optional: the hc (herdr-core) command
herdr_app_cmd = "herdr-app"               # optional: the herdr app CLI
client = "auto"                           # optional: what Enter acts on (see Opening sessions)
```

The other hub settings (`projects_dir`, `recent_days`,
`sync_cmd`) are in the example under [Configuration](#configuration).

Start the hub with `perchd` in any terminal, or as an hc-tui popup (see
[As an hc-tui popup](#as-an-hc-tui-popup)). It uses SSH ControlMaster, so refreshes are fast after the first
connection. The first screen comes from a cache (`tui_cache.json`), then hc
and each host are read in the background, in parallel. A host that does not
answer gets one dim line under the accounts ("server2: perchd not installed —
run perchd deploy server2", or "unreachable"). The accounts at the top are
merged over all hosts by email, so each account shows once.

Live terminals come from one `hc connect` session on the laptop
(`terminal.list`, plus the `hc-tui` and `herdr-app` documents):
the hc core (the one hc-tui shows) lists the terminals of all its machines. A
live session is a terminal with an agent status. The git root of a path is
found on the path's own machine: on this machine directly, on a remote one with
one batched `perchd roots --json PATH...` call (cached per machine and path).
Remembered folders that turn out to sit inside a git root are merged into it.
A session that is live anywhere is never resumed a second time: Enter on it
focuses its terminal. A local terminal has an address like `t7`, a remote one `server1/t7`. The part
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

`perchd sessions --json PATH` lists the last 10 Claude Code sessions of a
directory on this machine (with `--harness all`, the agy sessions too, see
[Other coding agents](#other-coding-agents)); `perchd sessions --json` gives tokens today per
project. The hub calls these on each host over SSH. The command reads the
transcripts in `~/.claude/projects/` and in the cswap session profiles
(`~/.local/share/claude-swap/sessions/*/projects/`) and caches the result per
file by size and modification time. A project also lists the sessions started
in its subfolders (the git root of the transcript's cwd is the project), the
same rule the hub's project list uses.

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

### The herdr app

The herdr app (`herdr-app`) runs on the same core. With `client = "herdr-app"`,
or `auto` when no hc-tui runs and `herdr-app status` answers (checked at most
every 5 s), Enter uses the app's CLI instead of the layout document; the table
above applies, with the app's spaces. `client = "hc-tui"` or `"attach"` forces
one way; `auto` picks hc-tui (also in `--popup`), then the app, then attach.
`perchd --client {auto,hc-tui,herdr-app,attach}` (also `perchd tui --client`)
overrides `client` for that run; `perchd --popup --client herdr-app` acts on the app.
The hub never writes the app's document. It reads it (`herdr-app` document of
the machine) only to find the space: the space the folder's live terminals
belong to if the app has it, else the first space whose folder is the
folder. Commands (`--space`, `--folder`, `--argv` as for the session, remote
ids carry a `MACHINE/` prefix; `--name` is the folder name):

| Action | Command |
|---|---|
| live session | `herdr-app do pane.focus --terminal ADDRESS` (if that fails, `agent.focus --terminal ADDRESS`) |
| new or resumed, space found | `herdr-app do tab.new --space [MACHINE/]SPACE --folder PATH --argv '[...]' --focus true --name NAME` |
| no space | `herdr-app do space.new --folder PATH --argv '[...]' --focus true --name NAME [--machine MACHINE]` |

`ADDRESS` is the terminal address as `hc` shows it (`t7`, `server1/t7`).
`HERDR_APP_HOME` in the hub's environment selects the app window. Every call
and its answer go to `hc.log`.

Without a client, Enter on a live session runs `hc attach ADDRESS` in the hub's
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
(or ↓ / ↑) move, l (or → or Enter) opens (on a project, Enter opens its latest session and l the list), h (or ← or Backspace) goes back; h
does nothing on the home screen. Letters typed into a text field, form or
filter always type. q closes the hub from any screen, also from a dialog or
form; in a text field it types a q, so press Esc first. Esc only cancels (a
text field, the filter, a form, a dialog); with nothing to cancel it does
nothing and does not go back.

The key bar shows only the actions that apply to the selected row. It leaves out
the moving and opening keys (j k, Enter, l, h, arrows, PgUp PgDn) and the keys
that work the same everywhere (q, Esc, /, i, o, a, 0-9, b, c, s, S, p, R). `?` opens a
list of every key of the current screen, grouped; Esc, q or ? closes it.
The autorun
keys (- +, space, r, e, u, A, L) appear when the row's folder is marked for
autorun (r also on an unmarked project that has settings), u only when the
project is blocked, K only on a live idle session,
N and M only on a session row, H only when something is hidden. A key that
does not apply does nothing or shows a short notice. Easy-to-undo actions
(forget, unmark) have no confirm, only a notice: unmark (m) turns autorun off
and keeps the project's settings in the host config (`marked = false`), so m
again restores them. Kill, move and copying credentials ask an inline
question in the key bar: y yes · n (or Esc) no.

| Projects (home) | |
|---|---|
| Enter | open the latest session: focus a live agent (waiting, then working, then idle), else a live terminal, else resume the newest past session (Claude or agy, with its own agent) in a new tab; a folder with no session opens the list |
| l, → | open the folder (its session list) |
| / | filter by name (fuzzy: `pchd` finds perchd) or path; Esc stops typing and keeps the filter (keys act on the filtered list), a second Esc clears it |
| i | open the inbox screen (also a click on the inbox line) |
| o | only closed folders (no live terminal) / all; combines with / |
| a | only folders marked for autorun (hidden ones too) / all; combines with / |
| 0 / 1-9 | all machines / only the n-th machine in hosts.toml (again: all); `@name` in the filter does the same |
| m | mark for autorun (or unmark) |
| x | forget a closed folder |
| H | show or hide older and forgotten folders |
| - / + (or =) | autorun priority -5 / +5 |
| r | autorun: run now (ignores the run window, not the cap) |
| w | answer a blocked project: opens a field under the BLOCKED text; Enter runs `perchd answer` (keeps the answer for the next run, unblocks, starts a run if the limits allow), Esc cancels |
| space / u / e / A / L | pause / unblock / edit project (list: Enter edits a text row or picks the next option, saved at once) / change account / last run output |
| b / c | budget screen / cswap accounts screen |
| p / s | pause everything / settings list: Enter edits a value, saved on all machines |
| S | open config.toml and hosts.toml in $VISUAL/$EDITOR (nvim if unset); reloaded on exit |
| R / q | refresh / close the hub |

| Project (one folder) | |
|---|---|
| l, →, Enter | open the selected session (see Opening sessions) |
| h, ← | back to the home screen |
| a s d f g y i o p z x b | open the session with that letter |
| c | all past sessions, or the newest 6 |
| n | new Claude session in the folder |
| t | new session with another agent (agy), with a list when there are several |
| K | end an idle live session (after y); refused while it works |
| N | a one-line note on the session, shown dim after its title |
| M | move the session to another folder, on any machine (see [Moving sessions](#moving-sessions)) |
| T | send the whole project to another machine (see [Sending a project](#sending-a-project)) |
| v | preview: conversation / raw terminal screen (live sessions) |
| PgUp / PgDn | scroll the preview |
| m, r, - / +, space, u, e, L | same as on the home screen (autorun keys need m) |

The preview shows the selected session as a conversation, read from its
transcript (`perchd transcript --json ID` on the session's machine): the last
30 exchanges, newest at the bottom. Your prompts are blue (`❯ text`), slash
commands show as `❯ /name args`, each reply shows its first 4 lines (a dim `…`
when cut), and the tool calls of a turn are one dim line (`· ran 3 commands ·
edited 2 files · read 5 files`). Hook output, meta entries and command
wrappers are left out. Only the last 3 MB of a big transcript are read; the
result is cached by file, size and modification time. A live session shows
the same view (its session comes from `perchd live-ids` on its machine, see
[Other coding agents](#other-coding-agents)); `v` switches to its raw terminal
screen.

On the budget screen, j / k (↓ / ↑) select a day (Day 1..7 of that account's week),
- and + (or =) change that account's allowance on that day by 1 %, and
Tab moves to the next account. On the accounts screen, `n` sets an alias, `x`
enables or disables an account, `+` adds an account, and `C` copies all
accounts to another host.

## Inbox

The config key `inbox` (default `[]`, for example `["~/assistant"]`) lists folders where you
start loose questions. The home screen shows them as one line above the projects
(`inbox  9 sessions, 1 live`, with waiting and working counts). `i` or a click on the line
opens the inbox screen: one row per session (title or first prompt,
note, machine, live state, age), live ones first. Sessions from the last 14 days
are listed (hosts.toml `recent_days`); older ones and ones marked done are folded
into "+N more", and H shows them. A session you resumed inside a project folder
is left out: Claude Code keeps a copy of it under that project, and the hub lists it there.
`/` filters by title, first prompt and note, `0-9`
by machine, h, left or Esc go back. A filter text on the home screen also lists the
matching inbox sessions at the top of the table, with the same keys.

| Inbox row | |
|---|---|
| x | mark a closed session done (hidden; H shows it, x again restores it) |
| Enter | focus the live session, or resume the past one |
| P | promote to a project: name (default: a slug of the title), then the folder (default `~/projects/NAME`, hosts.toml `projects_dir`), then `git init?` y/n. The hub makes the folder, moves the session there and resumes it in a new space named after the folder |
| > | move the session to the suggested project (after y) |
| N, M, K | note, move, end, as on the project screen |

The suggestion (dim `→ name?` on the row) is the git root outside the inbox
that holds most of the session's work: file paths of Read, Edit and Write
calls and `cd` targets of Bash calls. It needs at least 3 hits and a majority.

Notes are stored in `hub.json`, keyed by the Claude session id.

## Sending a project

`T` on a project row (home or project screen) sends the folder (with `.git`
and untracked files) and all its Claude sessions to another machine, from the
row's machine to the one you pick (a letter key). It never deletes or stops
anything: the source stays as it is, live sessions keep running there and the
target gets them as of now. Steps: pick the machine, read the plan (size, new
or older copy, sessions, what is left out), ⏎ sends, Esc during the copy lets it
run on in the background; at the end ⏎ resumes the newest session there.

The hub runs `perchd project-info PATH --json` on both machines,
`perchd pack-project PATH` (tar.gz on stdout) on the source and
`perchd unpack-project PATH` (stdin) on the target, then `export-session` and
`import-session --replace-if-prefix` per session (a session already there is replaced only by a longer copy that extends it; if both grew it is kept and the done screen says "N changed on both sides, kept"). The folder goes to the same path; below the source user's home it goes
below `~` on the target. The data passes through the hub; above 2 GB it refuses.

Left out: `.venv`, `node_modules`, `__pycache__`, `.pytest_cache`, `.pytest_tmp`,
`.ruff_cache`, `.mypy_cache`, `.env*`, `*.pem`, `*.key`, and the patterns of a
`.handoff-exclude` file in the folder (one per line, matched with fnmatch on a
file or folder name or on its path in the project; `#` starts a comment).

It stops, with the reason on screen, when the target already has commits the
source lacks (it lists up to 3; send from the target first), when the target
has uncommitted or untracked files that differ from the source's copy (lists up to 3), or when the target folder has
files and one side is not a git folder.

## Moving sessions

`M` opens a list of the folders on all machines (type to filter, or type a
path that starts with `/` or `~`, or `MACHINE:/path`; ↑ / ↓ choose, or Tab to the list for j / k / l / h). After y, the hub runs `perchd move-session ID TARGET
--from FOLDER` on the folder's host (over SSH for another machine). The command:

1. copies `ID.jsonl` and its `ID/` folder (subagents, tool results) to
   `state/moved-backups/`,
2. moves them to the directory Claude Code uses for TARGET, in the same place
   (`~/.claude/projects/` or the same cswap profile),
3. changes every `cwd` field at or below FOLDER to the same place below TARGET.

For a folder on another machine the hub runs `perchd export-session ID`
on the source, `perchd import-session TARGET` on the target (the transcript
and its folder go to `~/.claude/projects/` there, `cwd` fields rewritten),
then `perchd retire-session ID` on the source, which moves the source files
to `state/moved-backups/`. A transcript from a cswap profile goes to the
default `~/.claude` on the target; the hub says so. When TARGET does not exist
there, the hub offers to show a command that copies the folder there first
(hosts.toml `sync_cmd`, default `rsync -a {path}/ {host}:{target}/`); it only
prints it.

Claude Code keeps no session index: `claude --resume ID` looks for `ID.jsonl`
in the directory of the current folder and then in all project directories,
so the moved file is all it needs. A live session moves only when it is idle:
the hub ends it, moves it, and resumes it in TARGET (see [Opening sessions](#opening-sessions)); it
refuses while the session works.

## Other coding agents

perchd reads the sessions of each coding agent ("harness") on each machine
through a small adapter in `src/perchd/harness.py`. Claude Code and the Google
Antigravity CLI (`agy`) have one.

| | Claude Code | agy |
|---|---|---|
| live sessions | hc status app `claude-code` | hc status app `antigravity` |
| past sessions | `~/.claude/projects/` | `~/.gemini/antigravity-cli/` |
| resume | `claude --resume ID` (cswap for a pinned account) | `agy --resume ID` |
| preview | conversation from the transcript | title and your prompts (live: terminal screen) |
| tokens, move, inbox, autorun, accounts | yes | no |

In the hub, an "agent" column in the project and session lists names the
agent of each row (`claude` or `agy`). It shows only when a listed row has
another agent than Claude Code. `/agy` (or `/antigravity`)
in the home filter finds the folders where agy worked. `t` on a project starts
a new agy session there with the project's `agy_args` (default
`--dangerously-skip-permissions`, like `claude_args`).

**agy sessions.** An interactive session is a conversation in
`conversation_summaries.db` that you typed into: it appears in
`history.jsonl`. `agy -p` runs and sub-agents (`nesting_depth` above 0) are
left out, and so are conversations without their `conversations/ID.db`. The
folder is the first of its workspace folders, grouped by git root like Claude
sessions (a session started in a subfolder shows in the project). The title is
agy's own. On a new session agy can write the title later, then the first
prompt shows. perchd opens the database read-only and never writes to agy's
files. If the format changes, perchd prints a warning and lists no agy sessions.

**Which session a live terminal runs.** `perchd live-ids --json` prints
`{pid: {harness, session_id, ppids}}` for the running agents on its machine. For
Claude Code it reads `~/.claude/sessions/PID.json` (checked against the
process start time), which names the session after `/clear` or `/resume` too.
For agy it reads which `presence/ID.lock` the process holds open. `ppids` (up
to 3 parent processes) match a terminal whose program starts the agent as a
child, such as `cswap run`. The hub calls it on each machine with every
refresh and fills the ids in when the answers arrive. The `--resume ID` on a
command line is used only for a machine whose perchd has no `live-ids`. With
the id, a live session and its past row are one row, and Enter on a past
session that is live somewhere focuses that terminal.

On a project without a live session, Enter resumes the newest past session of
any agent, with that agent (`claude --resume` or `agy --resume`).

**Older perchd on a machine.** `perchd sessions --recent DAYS` and
`perchd sessions PATH` list Claude sessions only, as before. The hub adds
`--harness all` (every row then has `harness` and each folder `harnesses`).
A hub that finds an older perchd falls back to Claude sessions and asks again
after 5 minutes. A row without `harness` is a Claude session.

### Adding an agent

1. In `harness.py`, subclass `Harness`: `name`, `label`,
   `apps` (the hc status app), `argv0` (program names), `caps`, the resume
   flag, and the methods `installed`, `recent`, `list_sessions`, `live_ids`.
   Rows need the fields the hub reads: `id`, `harness`, `last_activity` (ISO,
   in the configured zone, see `sessions._iso`), `prompt`, `title`, `tokens`,
   `cache_read`, `messages`, `file`, `account` and `profile_account`. Use safe
   defaults where the agent has no such data.
2. Add it to `HARNESSES`.
3. Add `<name>_cmd` and `<name>_enabled` to `core.DEFAULTS`,
   `<name>_args` to `core.PROJECT_DEFAULTS`, and both to `examples.py`.
4. Add tests with fixture files in `tests/`, and run `uv run pytest`.

## As an hc-tui popup

`perchd --popup` is for an hc-tui popup key. q closes the hub from any
screen (in a text field press Esc first), Esc only cancels, Backspace (or h,
←) goes back one screen, and a successful Enter closes the hub, so hc-tui shows the
session at once. Quitting kills the hub's hc and SSH calls and does not wait
for them. Add to `~/.config/herdr/config.toml`:

```toml
[[keys.command]]
key = "prefix+a"
type = "popup"
command = "perchd --popup"
description = "perchd hub"
machine = "local"
width = "90%"
height = "90%"
```

### Resident hub (herdr app)

`perchd --popup --resident --client herdr-app` keeps one hub running so it opens
at once. `contrib/herdr-app-mod/perchd/` is a mod that uses it on Alt+P (see
`contrib/herdr-app-mod/README.md`):

- Alt+P shows the hub terminal (label `perchd.hub=1`) as a peek over the tab; if
  none runs, it starts one first (about 0.4 s, once).
- q, and a successful Enter, hide the hub: it closes the peek with
  `herdr-app do overlay.close` (the overlay id from `herdr-app status`; logged
  in `state/hc.log`) and goes back to a clean projects screen (no filter, cursor
  on the first project, other screens closed). Alt+P while the hub shows also
  hides it.
- Hidden, the hub keeps its data and refreshes every 2 minutes instead of every
  20 s. The first key, click or focus-in after it shows again refreshes at once.
- If perchd's own source files changed since the hub started (an update), q and
  Enter end the hub instead of hiding it, so the next Alt+P starts the new code.
  The hub also ends if closing the peek fails.
- An idle hub uses about 50 MB of memory (RSS, measured with three machines).
- `perchd stop` ends it (`hc kill` on each terminal labelled `perchd.hub=1`).

`--resident` hides only in the herdr app. With any other client q and Enter end
the hub as with `--popup`. hc-tui has no resident variant: its persistent floats
(`persistent = true`) belong to one tab each (one hub per tab), cannot be hidden
by the program inside, and come back when you return to a tab you left by a
jump. Keep the one-shot popup above for hc-tui.

## Hyprland window

`perchd --window` (also `perchd tui --window`) is a resident hub in its own
foot window on Hyprland. Enter acts on the client from hosts.toml as usual
(`auto`: hc-tui).

| Command | Does |
|---|---|
| `perchd show` | the window hub runs: move its window to the active workspace and focus it; none runs: open one, visible (`foot --app-id=perchd --title=perchd -e perchd --window`) |
| `perchd start` | open the window hub unless it runs; it hides itself once it finds its window (for `hl.on("hyprland.start", ...)`) |
| `perchd stop` | end the window hub and the herdr app resident hubs |
| `perchd --window` | the hub itself; a second one only shows the running one and exits |

- The hub finds its window in Hyprland's `j/clients`: class `perchd` whose pid
  is an ancestor of the hub process (foot runs the hub). It tries for about 3 s
  after start.
- q and a successful Enter hide the window: it moves to `special:perchd`
  (`hl.dsp.window.move`, `follow = false`) and the hub goes back to a clean
  projects screen. `show` moves it to the active workspace and focuses it
  (`hl.dsp.focus`), and refreshes if the last refresh is more than 2 s old.
- Without Hyprland (`HYPRLAND_INSTANCE_SIGNATURE` unset), or when a Hyprland
  call fails, q ends the hub. If perchd's source files changed since start, q
  and Enter end the hub, so the next `perchd show` starts the new code.
- Hidden, the hub refreshes every 2 minutes, as the herdr app resident hub.
- Socket: `$XDG_RUNTIME_DIR/perchd.sock` (else `/run/user/UID/perchd.sock`),
  mode 0600. One line per connection, `show` or `stop`; the answer is `ok` or
  `error ...`. `perchd show` and `perchd start` poke it before any heavy
  import (the hub code and Textual are not loaded).

Hyprland config (Lua): see [Hyprland window](../README.md#hyprland-window) in
the README.

## Autorun

Every tick samples usage. Inside the run window (default 17:00 to 07:00), each
tick starts at most one run. Up to `max_parallel_runs` runs (default 2) go at
once on a machine, never two of one project; `perchd set max_parallel_runs 1`,
or `-` / `+` on that machine's row in the hub's settings (`s`), changes it. With
more than 1, the timer's tick starts each run in its own transient user unit
(`systemd-run --user --collect --unit perchd-run-PROJECT-TIME`) and ends, so
that the next tick is not blocked; without `systemd-run`, or when it fails, the
tick runs the project itself. Runs on one account share its usage: each stops
when the account reaches its allowance or a limit. A run finds the project's plan (CLAUDE.md,
AGENTS.md, AUTORUN.md, a roadmap or plan file, open issues, OpenSpec changes)
and works through it step by step, with a local commit per step. When a project
needs a decision from you, the session writes the reason to
`<project>/.perchd/BLOCKED`. A project whose roadmap checkboxes are all ticked
is "done" and is not started. So is a project whose run found nothing left to
do: the run writes `<project>/.perchd/DONE`, and perchd moves that line to
`finished.json` in the state folder. Scheduled runs start again after a new
commit or a change of the roadmap file; `perchd run-now` starts one at once.

Before a run starts (scheduled or `run-now`) perchd syncs the project's git
copy, in code. Not a git repo: runs. `git fetch` fails (offline): runs, note
"not synced: fetch failed". No upstream: runs. Uncommitted changes to tracked
files: not run, "needs sync: uncommitted changes". Behind only: `git merge
--ff-only`, note "pulled N commits" (a failed merge: not run). Ahead only:
runs. Ahead and behind: not run, "needs sync: N ahead, M behind origin". A
project that is not run gets the state "needs sync" and its reason in
`needs_sync.json` in the state dir; the same tick tries the next project. Every
tick checks again, so the mark clears once the copy is in sync (`perchd unblock`
clears it too). The note is `sync` in the run record.

Every run prompt, a custom one too, ends with a rule for shared projects: look
at remote branches, open pull requests, issue assignees and recent commits by
others, skip what is taken, and write `.perchd/BLOCKED` if nothing is free.

During a run, a watchdog samples usage every 5 minutes (every 2 minutes while
more than one run goes) and stops the run
(SIGTERM to its process group, SIGKILL 30 s later) for one of these reasons,
recorded as `stopped` in the run record:

- `cap`: the account's 7-day % reached its allowance so far;
- `5h limit` or `7d limit`: above `max_5h_pct` or `max_7d_pct`;
- `window end`: the run window closed (not for `perchd run-now`);
- `weekly reset`: the account's weekly reset passed;
- `stopped by hand`: `perchd stop-run [NAME]` asked it to stop. The run checks
  for that request every 5 s; `stop-run` waits until the run has ended. With
  several runs going, give the project name.

`stopped` is null when the run ended by itself. The record also has `manual`
(true for `run-now`). The hub and `perchd log` show the end reason: `stopped`
(`cap` is shown as `allowance`), else `blocked`, `finished` (exit 0),
`time limit` (124), `killed` (143) or `failed (exit N)`. Records from older
versions have no `stopped` or `manual`.

While a run goes, its record `runs/PROJECT.json` in the state folder also has
`manual`, and `perchd status --json` lists every going run in `runs` (`running`
is the oldest one, for older hubs). Each has `limits` (used and allowed %, 5h and 7d limits, weekly reset,
window end for scheduled runs) and `commits`, `last_ts`, `last` (git
commits since the run started). `parallel` in a run record names the other
projects that ran during it; their usage is part of the same 7-day change, so
`perchd show` marks it "shared with". A run that an older perchd started (lock
`run.lock`, record `running.json`) counts as a run too. With `max_minutes` above 0,
`timeout` also ends a run after that many minutes (default 0: no time limit).

Config: `~/.config/perchd/config.toml` (see [Configuration](#configuration)). State
and logs: `~/.local/state/perchd/`. Set `PERCHD_HOME` to move both, for tests
(`AUTORUN_HOME` still works in this version).

All days and clock times use one time zone, config `timezone` (default: the
machine's own zone): the run window, "today", the daily allowances and the budget
days. Set the same `timezone` on every host, so that a server in UTC keeps the
same days as the laptop.
Times in the status JSON are ISO times with their offset.

A host is named by its hosts.toml / ssh name, never by `hostname` (two
containers can print the same one): the hub runs `perchd status --as NAME`;
without `--as`, config `host_name` is used, else `local`.

`perchd show NAME [--json]` prints everything this machine knows about one
project: config (path, account, priority, flags, custom or default prompt),
state, the full `.perchd/BLOCKED` text, the needs-sync reason, the running
run (start, by hand or scheduled, session, limits, commits, the first lines
of its last message read from the transcript) and the last run (times,
exit, end reason, account, 7-day % before and after, sync note, result text
from its log), and the number of runs today. An unknown name lists the
project names.

`perchd run-now NAME --note "TEXT"` starts a run with "Instruction for this
run from the user: TEXT" before the prompt. The note is not kept in the
config. It is passed to the background `tick --project` as a hidden `--note`
argument and stored as `note` in the run record.

Before it spawns that tick, `run-now` makes the tick's decision itself (fresh usage, run window
ignored). A refusal prints `not started: REASON` to stderr and exits 1. The git sync is checked
in the background run, so it can still stop that run.

`perchd answer NAME --note "TEXT"` is for a blocked project. It stores "You asked: BLOCKED text /
Answer from the user: TEXT" in `pending_notes.json` in the state folder, removes the BLOCKED files
and the needs-sync mark (as `unblock`), and starts a run when the same decision accepts. Its
exit code is 0 in both cases. The stored text goes before the prompt (and before a `--note`) of the next
run that really starts, is then removed, and is in that run's `note`. `perchd show` prints it as
`pending_note`; `perchd remove` deletes it.

To remove an autorun project by hand: `perchd remove NAME` on its machine.

## Caps

Accounts are named by email in allowances, project pins, usage samples and runs,
because cswap numbers differ per machine (account 3 on the laptop can be 5 on
a server). The local cswap number is looked up only when `cswap run` starts.
A project pinned to an account that is not on its machine waits with the
reason "account X not on this machine". Allowances and pins that an older version
saved by number are rewritten to emails at the next run (with that machine's
numbering). Commands accept an email or a local cswap number.

- `allowance_curve` (default `[5, 5, 5, 5, 5, 25, 50]`) is the allowance per
  day of each account's own week, in % of its weekly quota. Day 1 is the date
  of the account's last weekly reset, Day 7 the date before the next one, so
  each account has its own Day 1. The allowances add up: by day 1..7 the
  default allows 5, 10, 15, 20, 25, 50 and 100%. A run starts only while the
  account's 7-day usage (all usage, also your own sessions) is below the sum
  so far. The default leaves most of the week to you and lets autorun use the
  leftovers in the last two days before the reset. Without a known reset
  time, Day 1's allowance alone counts. `max_7d_pct` still applies.
- `[allowance."EMAIL"]` with keys `"1"` to `"7"` overrides single days for one account.
- No run starts in the last 15 minutes before an account's weekly reset.
- `perchd status --json` shows per account `day_index` (today's day of its
  week), `cap` (today's allowance), `allowed` (the sum so far) and
  `spend_today`; the budget has `day`, `cap` and a cumulative `allowed` per day.
- To set one account's allowance on Day 6 of its week:
  `perchd set cap you@example.com 6 30`. To remove it: `perchd set cap you@example.com 6 default`.
- To change the curve for all accounts: `perchd set allowance_curve '[5,5,5,5,5,25,50]'`
  (7 numbers, 0 or more).
- The old keys `daily_cap_pct` and `[caps."EMAIL"]` (per weekday) are ignored.
- Every machine reads the same account-wide usage from cswap. Therefore set allowances
  and window settings on all hosts. The TUI does this for you.
- To pin a project to one account: `perchd set project myproj account you@example.com`.
  The default is `"auto"`.

## Accounts

To add an account, the accounts screen (`+`) or `perchd add-account` runs
`claude auth login`, then `cswap add`. You log in to the new account in the
terminal; on a server this goes through `ssh -t`.

Do not use `cswap add-token` with a `claude setup-token` token. These tokens only
have the inference scope, so cswap cannot read their usage %, and the allowance
cannot work.

`C` copies the accounts with `cswap export -` piped to `cswap import -` on the
target host. This copies the login credentials. Accounts that already exist on
the target are kept.

hc writes (focus, new terminals, kills), run and attach calls, with their
answers, are logged to `hc.log` in the state dir.

## Install on a server

`perchd deploy` builds a wheel from a source checkout, so run it from a clone
of the repository (`uv run perchd deploy HOST` in the clone). From the laptop,
with the host's ssh name:

```bash
perchd deploy server1           # uv build here, scp the wheel, uv tool install --force there
perchd deploy server1 --timer   # the same, and `perchd install-timer` there (tick every 15 min)
```

`deploy` prints the perchd version on both ends and the timer state there. The host needs uv in
`~/.local/bin` and `loginctl enable-linger $USER`, so the timer runs while you
are logged out. By hand on the server: `uv tool install /path/to/perchd`,
then `perchd install-timer`.

You must install and log in to cswap and claude on the server first (see
[Accounts](#accounts)).

## Configuration

Every key is optional. `perchd config --example` prints this example; the
values shown are the defaults unless marked "example".

```toml
# ~/.config/perchd/config.toml: one per machine (laptop and every server).
# Every key is optional; the values shown are the defaults unless marked "example".

# Time zone of the run window, "today" and the budget days. Default: this
# machine's zone. Servers often run in UTC, so set the same zone on every host.
# timezone = "Europe/Berlin"                    # example

# host_name = "server1"                         # example: name in run records

# Run window for unattended runs (clock times in `timezone`; may cross midnight).
# start_time = "17:00"
# end_time = "07:00"
# paused = false                                # true: no unattended runs on this machine
# max_parallel_runs = 2                         # runs that may go at once on this machine (1 to 5);
#                                               # never two of one project

# Usage limits of each subscription account, in % of its weekly (7-day) limit.
# allowance_curve = [5, 5, 5, 5, 5, 25, 50]     # allowance of autorun per day of each account's own
#                                               # week (Day 1 starts at its weekly reset); it adds up:
#                                               # 5, 10, 15, 20, 25, 50, 100% allowed by day 1..7
# max_5h_pct = 80.0                             # skip or stop while the 5-hour window is above this
# max_7d_pct = 95.0                             # skip or stop while the 7-day window is above this
# max_minutes = 0                               # time limit of one run; 0 = none (the watchdog stops it)

# Per-account allowances for single days of its week, 1..7 (account = email as cswap shows it).
# [allowance."alice@example.com"]               # example
# "6" = 30
# "7" = 20

# Commands perchd calls.
# claude_cmd = "claude"
# cswap_cmd = "cswap"
# agy_cmd = "agy"                               # Google Antigravity CLI (found in ~/.local/bin too)

# Other coding agents next to Claude Code: their sessions show in the hub too.
# agy_enabled = true                            # off by itself when ~/.gemini/antigravity-cli is missing

# Folders where you start loose questions; the hub lists their sessions as an inbox.
# inbox = []
# inbox = ["~/assistant"]                       # example

# Prompt of an unattended run. The default tells it to find the project's plan
# (CLAUDE.md, AGENTS.md, AUTORUN.md, a roadmap, issues, OpenSpec), work through it
# step by step with a local commit per step, never push, and write the reason to
# .perchd/BLOCKED when it needs a decision. {roadmap}, if present, becomes the roadmap file.
# prompt = "Read {roadmap} and do the next unchecked item. ... write the reason to .perchd/BLOCKED and stop."

# A project marked for autorun (the hub's `m` key or `perchd add` writes these).
# [projects.myproject]                          # example
# path = "/home/user/projects/myproject"
# roadmap = "ROADMAP.md"                        # optional; its checkboxes show progress
# priority = 50                                 # higher runs first
# account = "auto"                              # or an email: always this account
# paused = false
# archived = false
# marked = true                                 # the one autorun switch; false: the timer never runs it
# claude_args = ["--dangerously-skip-permissions"]
# agy_args = ["--dangerously-skip-permissions"]   # flags of agy sessions the hub starts or resumes here
# prompt = "..."                                # overrides the global prompt
```

```toml
# ~/.config/perchd/hosts.toml: the hub's own settings (only on the machine that runs `perchd`).

# Machines the hub reads, in this order (keys 1-9). "local" is this machine;
# other names are ssh host names and must match the hc machine names.
# hosts = ["local"]
# hosts = ["local", "server1", "server2"]       # example

# remote_cmd = "~/.local/bin/perchd"            # perchd on the other machines
# hc_cmd = "hc"                                 # the herdr-core CLI
# herdr_app_cmd = "herdr-app"                   # the herdr app CLI (Enter steers its window)
# client = "auto"                               # what Enter acts on: "auto" (hc-tui if it runs, else the
#                                               # herdr app if its window runs, else attach), "hc-tui",
#                                               # "herdr-app" or "attach" (in place, no client)

# projects_dir = "~/projects"                   # default parent folder when an inbox session becomes a project
# recent_days = 14                              # closed folders and inbox sessions older than this are folded

# Shown when a session moves to a folder that does not exist on the other machine.
# {path}: source folder, {source}: its machine, {host}: target machine, {target}: target folder.
# sync_cmd = "rsync -a {path}/ {host}:{target}/"
```

## Agent skill

`perchd skill install` writes the agent skill `SKILL.md` to
`~/.claude/skills/perchd/` (`--path DIR` for another folder). `perchd skill`
alone says whether the installed copy matches this version. `perchd deploy
HOST` reinstalls the skill on HOST and on this machine, when `~/.claude`
exists there. It tells Claude
Code agents what perchd is, every CLI command with its `--json` output, how
to set up a new machine, and the rules: check that a session is not live
before resuming it, change caps or unmark projects only when asked, never
`cswap switch`, and use `--json` instead of the TUI.

## Upgrading from autorun

perchd was called autorun before. The first start of perchd moves
`~/.config/autorun` and `~/.local/state/autorun` to the perchd folders (once;
a README in each old folder points to the new one) and prints what it moved.
`perchd deploy HOST` does the same on HOST and replaces old `autorun.service`
and `autorun.timer` units with `perchd.service` and `perchd.timer` in the same
timer state. A migrated config keeps the old defaults for `timezone` and
`inbox`.
