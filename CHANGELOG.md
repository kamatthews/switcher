# Changelog

## [Unreleased]

## [2.3.0] - 2026-11-30

### Added

- One switcher for Linux, macOS and Windows. Everything that differs between them lives in `switcher/host/`; the
  `macos` and `for-windows` branches are folded in.
- macOS: the process table is read with one `ps` per list tick where there is no `/proc`, so the list sees running
  agents, `switcher up` no longer starts a second copy of one, and idle agents sleep and wake as on Linux. Waiting
  notifications go through `osascript`.
- Windows, with psmux as the multiplexer on the switcher's own server and PowerShell panes. The chords are
  ctrl+alt+shift+arrows; notifications are toasts. Idle sleep, the history view and `switcher awake` are not on
  Windows yet.

### Changed

- The chords are bound by `switcher up` from one table (`switcher/chords.py`) and run this install's own Python;
  `switcher.conf` is gone.
- The model column reads a 1M-context session's model id (`claude-…[1m]`).
- The chords also work through the tmux prefix, `ctrl+b` then an arrow, for terminals that cannot send `ctrl+super`
  (macOS Terminal.app). They only act in the switcher's session, which `switcher up` marks with `@switcher`; elsewhere
  prefix+arrows still move between panes.
- And through `ctrl+shift+arrow`, with no prefix, in the switcher's session only; elsewhere the keys go on to the program.
  Terminal.app needs four key mappings in its profile first (README).

### Fixed

- Waking an agent that fell asleep before its first prompt starts its conversation instead of leaving a bare shell.
  Claude saves no conversation until the first prompt, so the wake's `--resume` found nothing, the typed message was
  lost and the list still showed the agent as running. The wake now falls back to `--session-id` with the same id.
- `switcher up` turns tmux's `focus-events` on, so agent panes no longer show Claude Code's hint to add it to
  `~/.tmux.conf`. tmux has it only as a server option, so it is on for every session on that server.
- `install.sh` no longer needs GNU `readlink -m` to find an old `switcher` link into the clone, so it works with macOS's
  `readlink`, and a relative link is recognised too.
- The `X` prompt, and the one before ending a busy agent the `A` key brings in, answer on one key: `y` says yes; `n`,
  Enter or Esc say no. They used to be a text box with "⏎ ok" under it, which read as if Enter confirmed; it cancelled,
  as did `Y` or `yes`, and the agent kept running. Typed answers (from the command line) take `Y` and `yes` too.
- Bringing in a background Claude Code session with `A` stops it through `claude stop` instead of a signal. A signal
  made Claude Code's background service relaunch it about 10 seconds later, so the conversation ran twice: once in the
  switcher and once in the background.
- The `A` list marks background sessions, and leaves out any copy of a conversation that already runs in the switcher.
  Bringing in a conversation the roster already has is refused.
- The "Pick a session" placeholder is closed when an agent is swapped in over it. It used to be parked in the
  agent's old window, where nothing used it again, so one more piled up each time the agent on screen was removed.
- The `A` list leaves out a session with no saved conversation yet (a fresh background one), and bringing one in is
  refused: its agent could only fail with "No conversation found".
- On macOS, text selected with the mouse reaches the clipboard. `switcher up` sets tmux's `copy-command` to `pbcopy`
  (unless you set one yourself). A drag copied only into tmux's own buffer, because Terminal.app ignores the escape
  sequence tmux uses to set the clipboard.
- `switcher setup` (and so `install.sh`) offers the Ghostty keybinds only when Ghostty is installed. Without it, setup
  explains the `ctrl+b`+arrow keys and, on macOS, the four Terminal.app mappings for ctrl+shift+arrow; it edits nothing.
- A new agent gets its own conversation. It used to start with `--continue`, which opens the newest conversation
  stored for the folder, and a conversation is stored under the folder it started in, so a new agent could open
  another agent's conversation (and rename it). The roster now saves a fresh id for each new agent, which starts with
  `--resume <id> || --session-id <id>`. Because of that, a new agent can now share a folder with a Claude session that
  is running there, or with another agent that has its own id.
- `X` and `G` act on the agent's roster name. They used the title Claude shows, which for an agent brought in with `A`
  can differ (`requirements-manager-web session` for `requirements-manager-web-session`), and then said "no agent named".
- Status messages (such as why an add was refused) stay up for 6 seconds instead of tmux's default 750 ms.
- Adding an agent to a folder where another Claude session is already running outside the switcher names that session
  and says how to clear the way. It used to say the new agent was "already running", which it was not.
- The tests keep their temp dirs under `/tmp` on macOS, where the default temp dir makes a socket path too long to bind.

## [2.2.2] - 2026-11-16

### Changed

- A sleeper's bridge marker (`~/.claude/bridge/sessions/<session id>.asleep`) also carries its folder as `"dir"`, so
  bridge can show it for a sleeper whose bridge record is gone.

## [2.2.1] - 2026-11-15

### Fixed

- The mouse wheel scrolls the agent list, so a list taller than its pane reaches its last rows without folding groups.
  Moving the cursor brings the list back to it.

## [2.2.0] - 2026-11-14

### Added

- Idle sleep: an agent grey for an hour has its Claude stopped to free memory, and a stand-in holds its pane with its
  last screen, frozen. Nothing that needs input, is ready for review, is working, is in the slot, or runs a background
  shell or Monitor sleeps. The list draws ☾ in place of the grey dot for a sleeper.
- The stand-in (`switcher asleep NAME`, which the switcher runs itself): type a message and press Enter to wake the
  agent with it as the first prompt, or Esc to wake it with nothing sent. The mouse wheel and PgUp/PgDn scroll back
  through the agent's conversation, read from its conversation file, so it reaches past compactions. It is drawn like
  Claude Code (prompt band, rendered markdown and tables), with a time on each prompt, day lines, bridge messages
  coloured by intent, recaps and turn times. ↑/↓ jump between prompts, the prompt being read stays pinned on the top
  row, ctrl+o expands tool calls, and ctrl+s switches to a summary: your prompts, bridge messages and the reply that ended each
  piece of work.
- A bridge ASK, or a bridge wake notice, wakes a sleeping recipient with `/bridge:bridge-inbox` as its first prompt. While an
  agent sleeps, `~/.claude/bridge/sessions/<session id>.asleep` says so.
- `switcher awake [DURATION|off]` lets an agent keep itself awake (default 4 h; the flag runs out by itself), and
  `switcher setup` offers a Claude Code rule that tells agents about it.
- Sleepers stay asleep across a list restart, `switcher down` and `up`.

## [2.1.0] - 2026-11-03

### Added

- `ctrl+super+d` demotes the agent on screen out of Active and shows the next Active agent (or the one above, at the
  bottom), so a triage can run from inside the conversations. In the list it is the same as `D`. It needs the new
  Ghostty keybind (`switcher setup` offers it) and, on GNOME, ctrl+super+d taken out of "show desktop" (see the README).
- A fourth state, ready for review (a violet dot): an agent that finished a turn you have not looked at since. It
  clears once the agent is shown on the right, even as a preview, or when you demote it. The title line counts these
  next to the waiting ones.

### Changed

- Active is sorted by state first, like the Claude mobile app: needs input, then ready for review, then working, then
  done, with the newest activity first within each. It was newest activity first regardless of state. The
  `ctrl+super+←/→` chords walk this same order. Groups put ready for review between needs input and working.
- `ctrl+super+↑` also visits agents ready for review, after every agent that needs input.
- `ctrl+super+↓` from inside the list now steps down to the next agent and previews it, skipping group headers and
  wrapping at the bottom, so you can keep pressing it to look through every agent. From anywhere else it still goes
  back to the list.

## [2.0.2] - 2026-10-19

### Changed

- `D` moves the cursor to the next Active agent (or the one above, at the bottom of Active) instead of following the
  demoted agent into its group, so a triage can press D straight down the list.

### Fixed

- The `?` keys popup scrolls on a short terminal (↑↓ or j k), and its "esc close" hint stays on screen.
- `switcher status` says where each agent is (`list`, `on screen`, `hidden`) instead of a window name that goes stale
  after previews swap panes.

## [2.0.1] - 2026-10-19

The first published build; 2.0.0 is the same switcher, but its pipeline failed before publishing.

### Fixed

- CI installs `jq`, which the status-line snippet test needs, so a tag's pipeline reaches the publish step.

## [2.0.0] - 2026-10-19

The first release for the team. One tmux session holds every Claude Code agent: a live, grouped list on the left, and
the chosen agent's real conversation on the right.

### Added

- The list: Active on top (most recent activity first), then collapsible groups, with state, title, age, model and
  context % per agent, and the question a waiting agent is asking.
- Moving through the list previews each agent on the right; Esc snaps back to the agent you were in.
- `ctrl+super` chords from anywhere: back to the list, previous / next Active agent, next agent waiting on you.
- `/` filter, `p` pin, `D` demote out of Active, `A` add a running Claude session or a new folder, `X` remove,
  `G` regroup, `n` desktop notifications on / off, `?` every key.
- Account and 5-hour / 7-day usage under the key line.
- `switcher setup` seeds an empty roster and offers the Ghostty keybinds and the status-line snippet (default No).
- `switcher restart` reloads the list after an update without touching any agent.
- `switcher --version`, from the git tag.
- Published to a package registry on each `vX.Y.Z` tag.

### Changed

- The list refreshes on a background thread once a second (chords still wake it at once), so it stays responsive
  while builds or tests load the machine.
