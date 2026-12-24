"""The commented example configuration printed by `perchd config --example`."""

CONFIG = '''\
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
'''

HOSTS = '''\
# ~/.config/perchd/hosts.toml: the hub's own settings (only on the machine that runs the hub).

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
'''

REF_START = "# ---- every setting, with its default: uncomment a line to change it ----"
REF_END = "# ---- end of the list; your settings follow ----"


def reference(example):
    """The commented list of settings that perchd keeps at the top of config.toml and hosts.toml."""
    return f"{REF_START}\n{example.rstrip()}\n{REF_END}\n\n"


def with_reference(text, example):
    """`text` with the reference list at its top (added once; perchd never rewrites hosts.toml)."""
    return text if REF_START in text else reference(example) + text
