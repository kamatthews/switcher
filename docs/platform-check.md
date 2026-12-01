# Checking the switcher on a real Mac or Windows machine

CI runs on Linux only. It proves the code is complete for all three systems and that the commands sent to a pane are
the ones intended. It cannot prove that macOS or Windows reads them as meant. A person does that here.

**When:** before a release, and after any change inside `switcher/host/`, to `switcher/chords.py`, or to a command
typed into a pane.

**How:** install from the branch or tag under test, in a spare terminal. Use a throwaway folder for the test agent.
Write down which step failed and what the screen showed; a screenshot or the pane's text is enough.

## Both systems

| # | Do | Expect |
|---|---|---|
| 1 | `switcher --version` | the version under test |
| 2 | `switcher setup` | it asks before changing any file; the key advice matches the table below |
| 3 | `switcher up` | the list on the left, "Pick a session on the left." on the right |
| 4 | Press ctrl-c in the right-hand pane | nothing closes |
| 5 | `A`, then "New agent", pick the throwaway folder | a new agent starts in it with a fresh conversation |
| 6 | Quit the switcher (`switcher down`), `switcher up` again | the same agent comes back with the same conversation |
| 7 | Add a second agent, then press each chord (table below) | the agent on the right changes; the demote chord moves it out of Active |
| 8 | Leave an agent asking a question, with another agent on screen | a desktop notification names the waiting agent |
| 9 | Drag across text in an agent with the mouse, then paste elsewhere | the selected text is pasted |
| 10 | `X` on the test agent, answer `y` | it is removed; its pane closes |
| 11 | `switcher down` | every pane ends; `switcher status` says "not running" |

## macOS only

| # | Do | Expect |
|---|---|---|
| M1 | With two agents running, watch Activity Monitor for `ps` | about one `ps` a second, not one per agent |
| M2 | `SWITCHER_SLEEP_AFTER_S=120 switcher restart`, leave an agent idle and off screen for 3 minutes | its row shows ☾; its Claude process is gone |
| M3 | Do the same with an agent that has a background shell running (`sleep 600` started by Claude) | it does **not** sleep |
| M4 | Select the sleeper, scroll up | its conversation scrolls back |
| M5 | Type a message in the sleeper's box, Enter | Claude starts again with the whole conversation and that message |
| M6 | In Terminal.app (not Ghostty): `ctrl+b` then an arrow | the agent changes; in a tmux session that is not the switcher's it still moves between panes |

## Windows only

| # | Do | Expect |
|---|---|---|
| W1 | In step 5, look at the new agent's pane | no PowerShell error; Claude is running (this line used `||` before, which PowerShell 5.1 does not have) |
| W2 | ctrl+alt+shift+d on an agent in Active | it is demoted **and the list shows the next one at once** (the request to the list used to be dropped) |
| W3 | `switcher awake` | it says agents never sleep on Windows and exits 0 |
| W4 | `uv run pytest -q tests/switcher/test_windows.py` from a clone | passes |

## Keys by system

| | Chords |
|---|---|
| Linux, Ghostty | ctrl+super+arrows, ctrl+super+d |
| macOS, Ghostty | ctrl+cmd+arrows, ctrl+cmd+d |
| macOS, Terminal.app | `ctrl+b` then an arrow; ctrl+shift+arrows after the four key mappings `switcher setup` prints |
| Windows | ctrl+alt+shift+arrows, ctrl+alt+shift+d |
