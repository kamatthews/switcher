"""Start and stop the switcher's tmux session, and add or remove one agent in it."""
import os
import re
import sys
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Callable, Mapping, Sequence

from switcher import chords, host
from switcher.host import Shell
from switcher.roster import Entry, Roster
from switcher.sessions import Session, end_background_session, end_session, has_conversation
from switcher.sleep import SleepStore
from switcher.tmuxctl import PLACEHOLDER_ROLE, Tmux, TmuxError


# This install's own switcher. -P keeps the current folder off the import path: without it, a pane or chord started
# inside another checkout of this repo would run that checkout's code.
OWN = (sys.executable, "-P", "-m", "switcher")


def commands_from_env(env: Mapping[str, str]) -> tuple[str, str]:
    """The agent command and the normal-permissions command. One AGENT_CMD override (a test dummy) replaces both."""
    agent = env.get("AGENT_CMD")
    return agent or "claude --dangerously-skip-permissions", env.get("TERMINAL_CMD") or agent or "claude"


def agent_command(e: Entry, base_cmd: str, normal_cmd: str, shell: Shell | None = None) -> str:
    """The line that starts an agent, in the pane shell's language. The base command is the user's own text."""
    shell = shell or host.current().shell
    cmd = normal_cmd if e.permissions == "normal" else base_cmd
    named = ["-n", e.name]
    if e.session_id:
        # On the first start there is nothing to resume yet: --resume exits 1 and --session-id starts the conversation
        # under that id, so every later start resumes exactly it.
        return shell.or_else(shell.with_args(cmd, [*named, "--resume", e.session_id]),
                             shell.with_args(cmd, [*named, "--session-id", e.session_id]))
    if e.resume_by_name:
        return shell.with_args(cmd, [*named, "--resume", e.name])
    # --continue fails on a folder with no conversation yet, and then -n alone starts a fresh one under that name.
    return shell.or_else(shell.with_args(cmd, [*named, "--continue"]), shell.with_args(cmd, named))


def _placeholder_args(list_pane: str, keep_focus: bool = False) -> list[str]:
    # What the right-hand slot shows until a session is chosen, and whenever the session in it is removed.
    return ["split-window", *(["-d"] if keep_focus else []), "-h", "-l", "75%", "-t", list_pane,
            "-P", "-F", "#{pane_id}", host.current().shell.placeholder()]


def placeholder(tmux: Tmux, list_pane: str, keep_focus: bool = False) -> str:
    return _mark_placeholder(tmux, tmux.command(*_placeholder_args(list_pane, keep_focus)).strip())


def _mark_placeholder(tmux: Tmux, pane: str) -> str:
    # Marked so a swap can close it rather than park it in a window where nothing would ever use it again.
    if pane:
        tmux.command("set-option", "-p", "-t", pane, "@role", PLACEHOLDER_ROLE)
    return pane


def refill_slot(tmux: Tmux, session: str, list_pane: str) -> bool:
    """Put a placeholder back when the slot's pane has exited and left the list alone in window ui. True if it did.

    With no slot there is nothing to swap an agent into, so every key in the list would quietly do nothing.
    """
    ui = [p for p in tmux.panes(session) if p.window_name == "ui"]
    # up marks the list only after making its own placeholder, so an unmarked list may still be getting one from up.
    if [(p.pane_id, p.role) for p in ui] != [(list_pane, "list")]:
        return False  # the slot is filled, or tmux could not list the panes and an empty answer proves nothing
    try:
        placeholder(tmux, list_pane, keep_focus=True)  # the user was in the list when the slot closed; leave them there
    except TmuxError:
        return False
    return True


def _start_agent(tmux: Tmux, session: str, e: Entry, base_cmd: str, normal_cmd: str, command: str | None = None) -> str:
    folder = os.path.expanduser(e.dir)
    pane = tmux.command("new-window", "-d", "-t", f"{session}:", "-n", e.name, "-c", folder, "-P", "-F", "#{pane_id}").strip()
    tmux.command("set-option", "-p", "-t", pane, "@agent", e.name)  # Claude rewrites pane titles, so this is the stable name
    shell = host.current().shell
    # Sent with Enter, not C-m: psmux types C-m as a literal ^M, and tmux takes either.
    tmux.command("send-keys", "-t", pane, shell.then_prompt(command or agent_command(e, base_cmd, normal_cmd, shell)),
                 "Enter")
    return pane


def own_command(ui_exe: str | None, args: Sequence[str], shell: Shell) -> str:
    """A line that runs this same switcher with `args`. ui_exe (SWITCHER_UI_CMD) is the user's own text and replaces
    `<this python> -m switcher`."""
    return shell.with_args(ui_exe, args) if ui_exe else shell.run([*OWN, *args])


def ui_command(session: str, ui_exe: str | None, shell: Shell | None = None) -> str:
    """The list pane's command."""
    shell = shell or host.current().shell
    return shell.with_env({"SESSION_NAME": session}, own_command(ui_exe, ["ui"], shell))


def _running_elsewhere(live_sessions: Sequence[Session], inside: set[str], name: str, folder: str) -> Session | None:
    """A live Claude outside this session that is the agent or sits in its folder. --continue would open its conversation twice."""
    return next((s for s in live_sessions
                 if s.pane_id not in inside and (os.path.normpath(s.cwd) == folder or s.name == name)), None)


def up(tmux: Tmux, roster: Roster, session: str, base_cmd: str, normal_cmd: str, ui_command: str = "switcher ui",
       live_sessions: Sequence[Session] = (), sleep: SleepStore | None = None,
       stand_in: Callable[[str], str] | None = None) -> list[str]:
    """Build the session, or rebuild it around the panes `down --keep-terminal` left. Returns warnings for skipped agents.

    An agent that was asleep when the session ended comes back asleep: its stand-in starts, not its Claude.
    """
    panes = tmux.panes(session)
    if any(p.role == "list" for p in panes):
        raise ValueError(f"{session} is already running")
    if not panes:
        list_pane = tmux.command("new-session", "-d", "-s", session, "-n", "ui", "-x", "300", "-y", "80",
                                 "-P", "-F", "#{pane_id}", ui_command).strip()
        placeholder(tmux, list_pane)
    else:
        in_ui = next((p for p in panes if p.window_name == "ui"), None)
        if in_ui:
            # A pane that was in the slot when down ran is alone in window ui: the list goes beside it.
            list_pane = tmux.command("split-window", "-h", "-b", "-l", "25%", "-t", in_ui.pane_id,
                                     "-P", "-F", "#{pane_id}", ui_command).strip()
        else:
            list_pane = tmux.command("new-window", "-d", "-t", f"{session}:", "-n", "ui",
                                     "-P", "-F", "#{pane_id}", ui_command).strip()
            placeholder(tmux, list_pane)
    tmux.command("set-option", "-p", "-t", list_pane, "@role", "list")
    tmux.command("set-option", "-t", session, "status", "off")
    tmux.command("set-option", "-t", session, "mouse", "on")  # session-scoped, so other sessions on the server keep their setting
    tmux.command("set-option", "-t", session, chords.SESSION_OPTION, "1")  # some chords only act where this is set
    # Claude Code asks for this in every pane until it is on. tmux only has it as a server option, not per session.
    tmux.command("set-option", "-s", "focus-events", "on")
    h = host.current()
    h.tune_session(tmux, session)
    # Bound from here, naming this install's own Python, so a chord runs the same code as the list.
    chords.bind(tmux, h.chord_groups, lambda sub: h.shell.run([*OWN, "ctl", sub]))
    already_there = {p.agent for p in panes if p.agent}  # survivors are never started a second time
    inside = {p.pane_id for p in tmux.panes(session)}
    warnings = []
    if sleep is not None:
        for name in sleep.names() - {e.name for e in roster.entries}:
            sleep.forget(name)  # removed from the roster while asleep: nothing will ever wake it
    for e in roster.entries:
        if e.name in already_there:
            continue
        folder = os.path.normpath(os.path.expanduser(e.dir))
        if not os.path.isdir(folder):
            warnings.append(f"{e.name}: folder {e.dir} does not exist, skipped")
            continue
        other = _running_elsewhere(live_sessions, inside, e.name, folder)
        if other:
            warnings.append(f"{e.name}: already running outside the switcher (pid {other.pid}), skipped")
            continue
        asleep = sleep is not None and stand_in is not None and sleep.read(e.name) is not None
        _start_agent(tmux, session, e, base_cmd, normal_cmd, command=stand_in(e.name) if asleep else None)
    tmux.fit_windows(session)
    return warnings


def restart_list(tmux: Tmux, session: str) -> str:
    """Start the list's process again in its own pane, so new code takes effect without touching any agent."""
    panes = tmux.panes(session)
    if not panes:
        raise ValueError(f"{session} is not running")
    pane = next((p.pane_id for p in panes if p.role == "list"), None)
    if pane is None:
        raise ValueError(f"{session} has no list pane: run `NO_ATTACH=1 switcher up` to add one")
    # respawn-pane reruns the pane's own start command and keeps the pane id and its @role, so nothing else is rewired.
    tmux.command("respawn-pane", "-k", "-t", pane)
    return pane


def down(tmux: Tmux, session: str, keep_terminal: bool, own_pane: str | None) -> None:
    panes = tmux.panes(session)
    if not panes:
        return
    terminal = next((p for p in panes if p.agent == "terminal-agents"), None)
    # Ending the session from inside the terminal agent's own pane would kill this command halfway through.
    if not keep_terminal and terminal and own_pane == terminal.pane_id:
        raise ValueError("this is the terminal agent's own pane; add --keep-terminal so down does not kill it")
    if keep_terminal and terminal:
        for p in panes:
            if p.pane_id != terminal.pane_id:
                try:
                    tmux.command("kill-pane", "-t", p.pane_id)
                except TmuxError:
                    pass  # already gone: closing an earlier pane can take its window with it
    else:
        tmux.command("kill-session", "-t", f"={session}")


def add_session(tmux: Tmux, roster: Roster, session: str, e: Entry, base_cmd: str, normal_cmd: str,
                live_sessions: Sequence[Session], group: str | None = None) -> None:
    if group is not None:
        e = replace(e, group=group)
    if not e.session_id and not e.resume_by_name:
        # Its own conversation, by id. --continue would open the newest conversation stored for the folder, which can
        # belong to another agent entirely (a conversation is stored under the folder it started in).
        e = replace(e, session_id=str(uuid.uuid4()))
    panes = tmux.panes(session)
    if not panes:
        raise ValueError(f"{session} is not running")
    folder = os.path.normpath(os.path.expanduser(e.dir))
    if not os.path.isdir(folder):
        raise ValueError(f"{e.dir} is not a folder")
    for other in roster.entries:
        if (os.path.normpath(os.path.expanduser(other.dir)) == folder and not other.session_id
                and not other.resume_by_name):
            # other --continues on its next start, and the newest conversation in this folder would then be this one.
            raise ValueError(f"{e.dir} is already used by {other.name}, which would pick up the new agent's conversation")
    inside = {p.pane_id for p in panes}
    other = next((s for s in live_sessions if s.pane_id not in inside and s.name == e.name), None)
    if other:
        raise ValueError(f"a Claude session named {e.name} is already running outside the switcher (pid {other.pid}); "
                         "close it first")
    roster.add(e)  # a duplicate name raises here, before anything is started
    _start_agent(tmux, session, e, base_cmd, normal_cmd)
    tmux.fit_windows(session)


def outside_sessions(live_sessions: Sequence[Session], inside: set[str]) -> list[Session]:
    """Live Claudes with no pane in the switcher: the ones the A key can bring in. A second copy of a conversation that
    already runs here is left out: bringing it in would run that conversation twice."""
    here = {s.session_id for s in live_sessions if s.pane_id in inside}
    return sorted((s for s in live_sessions if s.pane_id not in inside and s.session_id not in here),
                  key=lambda s: (s.name.lower(), s.pid))


def safe_name(title: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", title).strip("-._")


def adopt_session(tmux: Tmux, roster: Roster, session: str, s: Session, base_cmd: str, normal_cmd: str,
                  end: Callable[[int], bool] = end_session, group: str | None = None,
                  end_background: Callable[[str, int], bool] = end_background_session,
                  projects_dir: Path | None = None) -> str:
    """End an outside Claude and reopen its conversation here. Returns the agent's name.

    Every check runs before the outside copy is ended, so a refusal leaves it running untouched.
    """
    if not tmux.panes(session):
        raise ValueError(f"{session} is not running")
    folder = os.path.normpath(s.cwd)
    if not os.path.isdir(folder):
        raise ValueError(f"{s.cwd} is not a folder")
    name = safe_name(s.name) or safe_name(os.path.basename(folder)) or "agent"
    if any(x.name == name for x in roster.entries):
        raise ValueError(f"an agent named {name} is already in the roster")
    if projects_dir is not None and not has_conversation(projects_dir, s.session_id):
        raise ValueError(f"{s.name} has no saved conversation yet, so there is nothing to bring in")
    twin = next((x for x in roster.entries if x.session_id == s.session_id), None)
    if twin:
        raise ValueError(f"this conversation is already in the switcher as {twin.name}")
    for other in roster.entries:
        if os.path.normpath(os.path.expanduser(other.dir)) == folder and not (other.resume_by_name or other.session_id):
            # other opens the latest conversation in this folder on its next start, and that would be this one.
            raise ValueError(f"{folder} is already used by {other.name}, which would pick this conversation up")
    e = Entry(name, folder, session_id=s.session_id, group=group)
    if not (end_background(s.session_id, s.pid) if s.background else end(s.pid)):
        raise ValueError(f"could not end {s.name} (pid {s.pid}); nothing was added")
    try:
        _start_agent(tmux, session, e, base_cmd, normal_cmd)
    except TmuxError as err:
        raise ValueError(f"ended {s.name} but could not start it here ({err}); reopen it with claude --resume {s.session_id}")
    roster.add(e)
    tmux.fit_windows(session)
    return name


def remove_session(tmux: Tmux, roster: Roster, session: str, name: str, own_pane: str | None = None,
                   sleep: SleepStore | None = None) -> None:
    panes = tmux.panes(session)
    target = next((p for p in panes if p.agent == name), None)
    if target and target.pane_id == own_pane:
        raise ValueError(f"{name} is this command's own pane; remove it from another pane")
    roster.remove(name)  # KeyError when there is no such agent
    if sleep is not None:
        sleep.forget(name)
    if target is None:
        return
    occupant = tmux.slot_occupant(session)
    list_pane = next((p.pane_id for p in panes if p.role == "list"), None)
    if target.pane_id == occupant and list_pane:
        # One command list, which tmux runs without interleaving another client's commands. As two calls, the list's
        # tick could see the empty slot in between and add a second placeholder (see refill_slot).
        _mark_placeholder(tmux, tmux.command("kill-pane", "-t", target.pane_id, ";", *_placeholder_args(list_pane)).strip())
    else:
        tmux.command("kill-pane", "-t", target.pane_id)
