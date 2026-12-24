# perchd

A terminal hub for Claude Code projects and sessions on several machines, with
unattended night runs under per-account usage caps.

![The perchd home screen: project folders on three machines, their live sessions, account usage and autorun state](docs/img/home.png)

## Why perchd

A perch is where a bird rests between flights. Your projects and their agents
sit here, idle but ready, instead of as dozens of open tabs kept "for later".
The trailing d follows Unix daemon names (sshd, crond): a systemd timer runs
perchd in the background on each machine. Say it as "perched".

## Features

- **Every project on every machine.** One list of project folders (git roots)
  on the laptop and on servers reached over ssh.
- **Live and past sessions.** Live Claude Code sessions come from herdr-core
  (`hc`), the core behind the hc-tui terminal multiplexer. Past sessions come
  from the transcripts on each machine.
- **Other coding agents.** Sessions of the Google Antigravity CLI (`agy`) show
  next to the Claude sessions, with an "agent" column when there are any. Enter resumes them with
  `agy --resume`, and `t` starts a new one.
- **Conversation preview.** Your prompts, a short line of tool calls per turn
  and the start of each reply, for live and past sessions.
- **Enter jumps.** A live session gets the focus in hc-tui or the herdr app. A
  past one resumes in a new tab. Without either, the hub attaches in place.
- **Move sessions** to another folder, also to another machine. The transcript
  moves with its subagent files, and a backup stays behind.
- **Send a project** (`T`) to another machine, folder and sessions, so
  `claude --resume` goes on there. Nothing is deleted or stopped at the source.
- **Inbox** for loose one-off questions, with a suggested project per session
  and promote-to-project (new folder, optional `git init`, session moved and
  resumed).
- **Autorun.** Marked projects run unattended at night, step after step of
  their plan, under a weekly allowance per account that grows each day. Several Claude accounts are
  handled through cswap.
- **hc-tui popup, Hyprland window or standalone**, Tokyo Night colours, vim keys.
- **Agent skill.** `perchd skill install` teaches Claude Code agents the CLI.

## Requirements

- Linux, Python 3.13 or newer, [uv](https://docs.astral.sh/uv/)
- [Claude Code](https://docs.anthropic.com/en/docs/claude-code) (`claude`)

Optional:

- **herdr-core (`hc`) and hc-tui or the herdr app**: live sessions, and opening
  or resuming a session from the hub (`client` in hosts.toml picks the app). Without them the hub still lists folders and past
  sessions, and autorun works.
- **cswap (claude-swap)**: needed for autorun and the budget and accounts
  screens, also with a single account.
- **agy (Google Antigravity CLI)**: its sessions show next to the Claude
  sessions (see [Other coding agents](#other-coding-agents)).
- **ssh** to the other machines, with key login (the hub uses `BatchMode`).
- **systemd user timers** for autorun, and `loginctl enable-linger` on servers
  so the timer runs while you are logged out.

## Install

```bash
uv tool install git+https://github.com/klemengit/perchd
```

To install perchd on other machines with `perchd deploy`, work from a clone
(deploy builds a wheel from the source checkout):

```bash
git clone https://github.com/klemengit/perchd
cd perchd
uv run perchd deploy server1 --timer
```

## Quick start

```bash
perchd                  # open the hub (q closes it)
perchd config --example # every setting with its default
perchd skill install    # optional: the agent skill for Claude Code (`perchd skill` checks the installed copy)
perchd install-timer    # optional: autorun on this machine (systemd user timer)
```

perchd works without a config file; on one machine it shows this machine's
folders and sessions.

To see other machines, list them in `~/.config/perchd/hosts.toml` (see
[Several machines](#several-machines)).

## The hub

The home screen (above) lists project folders on all machines: live ones
first (waiting for you, then working, then idle), then closed folders with a
session in the last 14 days. Each group lists the folder with the newest
session activity first. A folder is the git root of a terminal's working
directory. At the top: each account's 7-day and 5-hour usage, how much of its
autorun allowance is left, and the autorun window.

Open a folder with `l` to see its live and past sessions and a preview of the
selected one; the letter in front of a session opens it, and `c` shows the older
past sessions. For a project marked for autorun, the section at the bottom shows
its state and priority, then the next decision and the last run with its end
reason. While a run goes, it shows instead who started it (by hand or
scheduled) and for how long, what stops it (allowance, 5h and 7d limits,
weekly reset, window end) and its current step. A run started by
hand shows `by hand`
on the home screen, and `by hand, past 05:00` once the window has closed.

![A project's sessions: a running autorun, one live session waiting for an answer, past sessions with tokens and account, the conversation preview, and the autorun strip with its limits and commits](docs/img/project.png)

The inbox collects sessions from the folders in the `inbox` setting, for
questions that do not belong to a project yet. A `→ name?` suggestion shows
the project that holds most of the session's file work; `>` moves it there,
and `P` makes a new project from the session.

![The inbox: one-off sessions on two machines, a note, and a suggested project](docs/img/inbox.png)

### Keys

The key bar at the bottom shows only the actions of the selected row. Press `?` on any screen to list every key, including moving and opening.

| Key | Action |
|---|---|
| j / k, ↓ / ↑ | move |
| Enter | open the latest session: focus a live one, else resume the newest past one |
| l, → | open the folder's session list (in the list: open the selected session) |
| h, ←, Backspace | back |
| n / t | new Claude session in the folder / new session with another agent (agy) |
| / | filter by name (fuzzy) or path (`@server1` filters by machine); while typing, ↑ ↓ or Alt+J / Alt+K move through the results and Enter opens one; Esc stops typing and keeps the filter, a second Esc clears it |
| 0 / 1-9 | all machines / only the n-th machine in hosts.toml |
| i | inbox |
| N / M / K | note on a session / move it / end an idle live session |
| T | send the project on the row (folder with .git, and all its Claude sessions) to another machine; the source stays as it is |
| v | live session: conversation or raw terminal screen |
| x / H | forget a closed folder / show hidden folders |
| m | mark the folder for autorun: the timer runs it in the run window (again: unmark, settings kept) |
| - + / space / r | autorun priority / pause / run now (also on an unmarked project) |
| b / c / s / S | budget / accounts / settings list (Enter edits a value, saved on all machines) / edit config files |
| q | close the hub (popup, resident or window hub: hide it) |

Every key, the inbox keys and the exact rules for where a session opens are in
the [reference](docs/reference.md#hub-keys).

### As an hc-tui popup

`perchd --popup` closes the hub after a successful Enter, so hc-tui shows
the session at once. Bind it to a key in `~/.config/herdr/config.toml`:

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

In the herdr app, the mod in `contrib/herdr-app-mod/` shows the hub on Alt+P
(install steps in its README). It runs one resident hub,
`perchd --popup --resident --client herdr-app`: q and a successful Enter hide it
instead of ending it, so the next Alt+P shows it at once. An idle hub uses
about 50 MB. `perchd stop` ends it.

### Hyprland window

On Hyprland the hub can wait in its own foot window (app-id `perchd`) in the
hidden workspace `special:perchd`. `perchd show` brings it to the current
workspace and focuses it at once; q and a successful Enter hide it again.
`perchd start` opens it hidden, `perchd stop` ends it. In `~/.config/hypr/` (Lua):

```lua
local perchd_bin = os.getenv("HOME") .. "/.local/bin/perchd"
hl.window_rule({ name = "perchd", match = { class = "^perchd$" }, float = true, center = true,
                 size = "1400 850", no_anim = true })
hl.on("hyprland.start", function () hl.exec_cmd(perchd_bin .. " start") end)
-- key: see below
hl.bind("SUPER + P", hl.dsp.exec_cmd(perchd_bin .. " show"))
```

`SUPER + P` is a placeholder: pick a free key. If no hub runs, `perchd show`
opens one. After an update of perchd, q ends the old hub and the next
`perchd show` starts the new one.
The hub also answers `open HOST PATH` on its socket (hop's closed projects, see below): it
opens that project as Enter on its row does, and its window stays hidden.

## perchd hop

`perchd hop` is an instant space switcher for hc-tui
on Hyprland. One resident process waits in its own foot window (app-id `hop`) in
the hidden workspace `special:hop`. A key press only pokes it over a unix socket,
so the list shows at once. It needs foot, Hyprland (Lua config) and herdr-core
(`hc`).

| Command | What it does |
|---|---|
| `perchd hop step` | Alt+Up/Down: show the list while Alt is held (hc-tui still switches spaces) |
| `perchd hop release` | Alt was released: hide the list |
| `perchd hop pick` | Alt+Space: show the list focused; a key or Enter jumps there |
| `perchd hop bar` | waybar module: one JSON line per change (optional) |
| `perchd hop start` / `perchd hop stop` | start or stop the resident process |
| `perchd hop dump` | print the current list as JSON, for debugging |

A finished session you have not looked at yet (hc-tui's `herdr.seen` label is behind
its turn) has a bright green ✓; once seen the ✓ is grey. The waybar module then has the
class `unseen`, unless something waits or failed.

In the focused list, type a row's key to jump, `j`/`k` move, `l` or Enter go,
`h` or Esc close, `p` opens perchd, and `c` shows the closed projects that perchd lists
(from its cache); their key or Enter opens one through the perchd window hub, which
starts parked if needed. If a space has several tabs, a digit right after the jump
picks a tab.

A project (its folder, on any machine) keeps the key it got the first time it was open,
in capitals for a row on another machine; the keys are in `~/.local/state/hop/keys.json`.
To give out keys anew, delete that file and restart hop. A closed project that was never
open, and a second row of the same folder, get a two-letter key that can change.

In `~/.config/hypr/` (Lua):

```lua
local hop = os.getenv("HOME") .. "/.local/bin/perchd hop"
hl.window_rule({ name = "hop", match = { class = "^hop$" }, float = true, center = true, size = "760 480",
                 no_initial_focus = true, no_anim = true, no_dim = true })
hl.on("hyprland.start", function () hl.exec_cmd(hop .. " start") end)

local hop_armed = false
for _, key in ipairs({ "up", "down" }) do
    hl.bind("ALT + " .. key, function ()
        hop_armed = true
        hl.exec_cmd(hop .. " step")
    end, { non_consuming = true })
end
hl.bind("ALT + SPACE", hl.dsp.exec_cmd(hop .. " pick"))

-- Alt release (left Alt 64, right Alt 108; state 0 = released)
hl.on("input.keyboard.key", function (code, _, state)
    if hop_armed and state == 0 and (code == 64 or code == 108) then
        hop_armed = false
        hl.exec_cmd(hop .. " release")
    end
end)
```

Settings are in `~/.config/hop/config.toml`, read each time the list opens:

```toml
start = "current"    # or "previous" (Enter swaps back) or "waiting" (a space that needs you)
```

The log is `~/.local/state/hop/hop.log`. After an update, run `perchd hop stop` and then
`perchd hop start`.

## Autorun and budgets

Press `m` on a folder to mark it for autorun. A systemd user timer runs
`perchd tick` every 15 minutes on each machine. Inside the run window
(default 17:00 to 07:00) each tick starts at most one unattended session
(`claude -p`). The default prompt tells it to find the project's plan
(CLAUDE.md, AGENTS.md, AUTORUN.md, a roadmap or plan file, open issues,
OpenSpec changes), do the next step, run the checks, commit locally and go on
to the following step until the plan is done. It never pushes.
When nothing is left to do, it says so in `.perchd/DONE`, and no more runs start
until the plan or the code changes.
When it needs a decision, it writes the reason to `.perchd/BLOCKED` and stops;
the hub shows the project as blocked until you clear it with `u`. Set your own
prompt per project or for all projects in `config.toml`.

Before each run perchd fetches the project's git remote and fast-forwards a
copy that is only behind. If the copy has uncommitted changes, or has commits
that origin lacks while origin has new ones, the project is not run. It shows
as "needs sync" with the reason; sync it yourself and the next tick clears the
mark. Every prompt, your own included, ends with a short rule: others may work
on the project too, so skip steps that already have a remote branch, an open
pull request, an assignee or recent commits by someone else.

A run starts only while an account is under its limits:

- `allowance_curve` (default `[5, 5, 5, 5, 5, 25, 50]`): the allowance per
  day of each account's own week, in % of its weekly quota. Day 1 starts at
  that account's weekly reset, so two accounts can be on different days. The
  allowances add up (5, 10, 15, 20, 25, 50, 100% by day 1..7), and autorun
  runs only while the account's total 7-day usage, your own sessions
  included, is below the sum so far. The default leaves most of the week to
  you and uses what is left in the last two days before the reset.
  `[allowance."EMAIL"]` overrides single days for one account;
- `max_5h_pct` (80) and `max_7d_pct` (95): no run while the 5-hour or 7-day
  usage is above this;
- `max_minutes` (0): a time limit per run, 0 for none.

Up to `max_parallel_runs` (default 2) runs go at once on one machine, never two
of one project. Set it per machine in the hub's settings (`s`, then `-` / `+`)
or with `perchd set max_parallel_runs N`.

A run goes on step after step. A watchdog checks usage every 5 minutes (every
2 while more than one run goes) and stops the run when the account reaches its allowance so far or a limit, when
the run window ends, or at the account's weekly reset. No run starts in the
last 15 minutes before a weekly reset.

Projects with a higher priority and fewer runs today go first. The account
with the soonest weekly reset goes first, unless the project is pinned to one
account.

The budget screen (`b`) shows each account's week, ordered from its weekly
reset, with the allowance per day and the actual spend per day; the line above
each account gives the sum allowed so far. `-` and `+` change the selected day (Day 1..7 of that account's week)
on all machines.

![The budget screen: the allowance per day of each account's week, the allowance so far and the spend, for two accounts](docs/img/budget.png)

The accounts screen (`c`) lists the cswap accounts on every machine. There you
set aliases, enable or disable an account, add one (it runs
`claude auth login`, then `cswap add`), or copy all accounts to another
machine.

![The accounts screen: two accounts on three machines with 5-hour and 7-day usage](docs/img/accounts.png)

> [!WARNING]
> Unattended runs use `claude --dangerously-skip-permissions` by default
> (project setting `claude_args`). Mark only projects where you accept that,
> ideally on a machine or container set up for it.

## Several machines

The hub reads the machines listed in `~/.config/perchd/hosts.toml` on the
machine that runs `perchd`:

```toml
hosts = ["local", "server1", "server2"]   # "local" is this machine; the rest are ssh host names
```

The names must match the machine names in hc, so that live terminals and
folders line up. Install perchd on each server from a clone:

```bash
perchd deploy server1           # uv build here, copy the wheel, uv tool install there
perchd deploy server1 --timer   # the same, and enable the autorun timer there
```

The server needs uv in `~/.local/bin`, and cswap and claude installed and
logged in. Set the same `timezone` on every machine, so that "today" and the
run window agree when a server runs in UTC.

## Configuration

Each machine has its own `~/.config/perchd/config.toml`: the run window,
limits, allowances and its autorun projects. `hosts.toml` holds the hub's own
settings. Every key is optional. `perchd config --example` prints both files
with every key and its default, and `S` in the hub opens them in your editor.

The settings you are most likely to change:

```toml
# config.toml (every machine)
timezone = "Europe/Berlin"        # default: this machine's zone
start_time = "17:00"              # autorun window, may cross midnight
end_time = "07:00"
allowance_curve = [5, 5, 5, 5, 5, 25, 50]  # % per day of each account's week, from its reset; adds up
inbox = ["~/inbox"]               # folders for one-off questions

[allowance."alice@example.com"]   # one account's allowance on Day 6 of its week
"6" = 30

# hosts.toml (the machine that runs the hub)
hosts = ["local", "server1"]
projects_dir = "~/projects"       # where a promoted inbox session goes
recent_days = 14                  # closed folders older than this are hidden
```

`s` in the hub changes the run window and limits on all machines at once (the
number of parallel runs per machine), and
`p` pauses autorun on all machines. The [reference](docs/reference.md#configuration) shows the full
example.

## Looking at and steering a project

```bash
perchd show NAME [--json]            # config, BLOCKED text, needs-sync reason, running run, last run and its result
perchd run-now NAME --note "TEXT"    # start a run now; the note goes before this run's prompt only
perchd answer NAME --note "TEXT"     # answer a blocked project: the note is kept for its next run, then unblock + run now
```

`perchd deploy HOST` also reinstalls the agent skill on HOST and on this
machine (when `~/.claude` exists there).

## Agent skill

```bash
perchd skill install    # writes ~/.claude/skills/perchd/SKILL.md (--path DIR for another folder)
```

The skill tells Claude Code agents what perchd is, every CLI command with its
`--json` output, how to set up a new machine, and the rules: check that a
session is not live before resuming it, change caps or unmark projects only
when asked, never run `cswap switch`, and use the CLI with `--json` instead of
the TUI.

## How it works

- **Live sessions** come from one `hc connect` session on the hub's machine.
  The hc core lists the terminals of all its machines; a terminal with an
  agent status is a live session.
- **Past sessions, tokens and the preview** come from the Claude Code
  transcripts (`~/.claude/projects/` and the cswap profiles), read by
  `perchd sessions`, `perchd transcript` and `perchd inbox` on each machine,
  over ssh for remote ones. Results are cached per file. agy sessions come
  from its own files, read only.
- **Which session a live terminal runs** comes from `perchd live-ids` on each
  machine: the file Claude Code keeps per running process
  (`~/.claude/sessions/PID.json`), and the conversation lock an agy process
  holds open.
- **Usage** comes from `cswap list` on each machine. Accounts are matched by
  email, because cswap numbers differ per machine.
- **Opening a session** in hc-tui writes its layout document the way hc-tui
  does, with a backup before each write.
- **State** lives in `~/.local/state/perchd/`: remembered folders and notes
  (`hub.json`), usage samples, runs and run logs.

The [reference](docs/reference.md) covers all of this in detail.

## Other coding agents

The hub lists the sessions of the Google Antigravity CLI (`agy`) the same way
as Claude sessions: live ones from hc, past ones from `~/.gemini/antigravity-cli`
on each machine. An "agent" column then names the agent of each row. Enter resumes a past one
(`agy --dangerously-skip-permissions --resume ID`, project setting `agy_args`), `t` in a
folder starts a new one, and `/agy` in the filter finds the folders where agy
worked. The preview of an agy session shows its title and your prompts, or the
terminal screen of a live one. Tokens, moving, the inbox, autorun and the
accounts stay Claude-only.

agy is on when its state folder exists. Set `agy_enabled = false` in
config.toml to turn it off on one machine. `agy_cmd` sets its command (default `agy`, also
found in `~/.local/bin`).

## Planned

More coding agents, in this order (see [Adding an agent](docs/reference.md#adding-an-agent)):

- **pi**: sessions, preview, resume, move and unattended runs (`pi -p`).
- **opencode**: sessions with tokens and cost, preview, resume and unattended runs (`opencode run`).
- **Codex**: sessions, resume and unattended runs (`codex exec`); the full preview follows once its session format is checked.

Account switching and usage caps stay Claude-only, as the other agents have no quota to read.

## License

MIT, see [LICENSE](LICENSE).
