"""The `switcher` command: up, attach, down, status, ui, ctl, add, remove, groups, awake."""
from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Mapping, Sequence

from switcher import ctl, host, launcher
from switcher.awake import AwakeFlags, run_awake
from switcher.groups import group_key
from switcher.ordering import state_of
from switcher.prefs import Prefs
from switcher.roster import Entry, Roster
from switcher.setup import ghostty_in_use, setup
from switcher.sleep import SleepStore, sleep_and_wake
from switcher.sessions import Session, end_session, has_conversation, load_sessions, with_titles
from switcher.slot import read_committed
from switcher.state import Paths, Poller, default_paths
from switcher.tmuxctl import Tmux, TmuxError, default_socket, occupant_in
from switcher.version import version
from switcher.wake import poke

if TYPE_CHECKING:  # only for the annotations: importing the TUI for real would load Textual into every chord
    from switcher.tui.app import Ask, Pick

USAGE = ("usage: switcher up | attach | down [--keep-terminal] | restart | status | ui | add NAME DIR | remove NAME\n"
         "       switcher setup [--seed-roster FILE] | --version\n"
         "       switcher awake [DURATION|off]\n"
         "       switcher ctl prev-active | next-active | next-waiting | focus-list | demote | select NAME")
_CTL = ("prev-active", "next-active", "next-waiting", "focus-list", "demote", "select")

NEW_AGENT = "+ new agent in a folder…"
NEW_GROUP = "+ new group…"
NO_GROUP = "no group"


class _Cancelled(Exception):
    """Raised by the group popup on Esc, because None already means "no group"."""


def _attach(session: str, env: Mapping[str, str]) -> None:
    socket = default_socket(env)
    argv = ["tmux", *(["-L", socket] if socket else []), "attach", "-t", session]
    host.current().attach(argv, session)


def _placeholder() -> None:
    """What the slot shows where the pane shell has no one-liner for it: a line, ignoring ctrl-c, until the pane is killed."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    print("Pick a session on the left.", flush=True)
    while True:
        time.sleep(3600)


def _add(name: str, folder: str, env: Mapping[str, str], tmux: Tmux, paths: Paths, group: str | None = None) -> None:
    roster = Roster.load(paths.roster_file)
    base, normal = launcher.commands_from_env(env)
    live = load_sessions(paths.sessions_dir, paths.status_dir)
    stored = folder if folder.startswith("~") else os.path.abspath(folder)
    launcher.add_session(tmux, roster, paths.tmux_session, Entry(name, stored), base, normal, live, group=group)
    roster.save(paths.roster_file)


def _remove(name: str, env: Mapping[str, str], tmux: Tmux, paths: Paths) -> None:
    roster = Roster.load(paths.roster_file)
    launcher.remove_session(tmux, roster, paths.tmux_session, name, own_pane=env.get("TMUX_PANE"),
                            sleep=SleepStore(paths.sleep_dir, paths.bridge_sessions_dir))
    roster.save(paths.roster_file)


def _status(tmux: Tmux, session: str) -> None:
    panes = tmux.panes(session)
    if not panes:
        print("not running")
        return
    slot = occupant_in(panes)
    for p in panes:
        # Where it is, not the window name: previews swap panes between windows, so the names stop matching the agents.
        place = "list" if p.role == "list" else "on screen" if p.pane_id == slot else "hidden"
        print(f"{p.agent or p.role or 'slot placeholder':<24} {p.pane_id:<6} {place}")


def _adopt(s: Session, env: Mapping[str, str], tmux: Tmux, paths: Paths, end: Callable[[int], bool],
           group: str | None = None) -> str:
    roster = Roster.load(paths.roster_file)
    base, normal = launcher.commands_from_env(env)
    name = launcher.adopt_session(tmux, roster, paths.tmux_session, s, base, normal, end=end, group=group,
                                  projects_dir=paths.sessions_dir.parent / "projects")
    roster.save(paths.roster_file)
    return name


def _labels(outside: Sequence[Session]) -> list[str]:
    width = max((len(s.name) for s in outside), default=0)
    home = os.path.expanduser("~")
    def short(cwd: str) -> str:
        return "~" + cwd[len(home):] if cwd == home or cwd.startswith(home + os.sep) else cwd

    # "background" marks a session Claude Code runs with no terminal, which is otherwise easy to take for a duplicate.
    return [f"{s.name:<{width}}  {state_of(s):<7}  {'background' if s.background else '':<10}  {short(s.cwd)}"
            for s in outside] + [NEW_AGENT]


def _existing_groups(roster: Roster) -> list[str]:
    """Each group once, in roster order, spelled as it first appears (the same rule the list's sections use)."""
    seen: dict[str, str] = {}
    for e in roster.entries:
        if e.group:
            seen.setdefault(group_key(e.group), e.group)
    return list(seen.values())


def _pick_group(title: str, roster: Roster, pick: Pick, ask: Ask, start: str | None) -> str | None:
    """The group popup shared by A and G. Returns the group, or None for no group."""
    groups = _existing_groups(roster)
    labels = [*groups, NEW_GROUP, NO_GROUP]
    keys = [group_key(g) for g in groups]
    initial = keys.index(group_key(start)) if start and group_key(start) in keys else len(labels) - 1
    choice = pick(title, labels, initial)
    if choice is None:
        raise _Cancelled
    if choice < len(groups):
        return groups[choice]
    if labels[choice] == NO_GROUP:
        return None
    typed = (ask("new group name: ") or "").strip()
    if not typed:
        raise _Cancelled
    # Typing "ops" when OPS exists joins it, keeping the spelling the list already shows.
    return groups[keys.index(group_key(typed))] if group_key(typed) in keys else typed


def _remember_group(paths: Paths, group: str | None) -> None:
    prefs = Prefs.load(paths.prefs_file)
    prefs.last_group = group
    try:
        prefs.save(paths.prefs_file)
    except OSError:
        pass  # only the next add's starting point is lost; the agent itself was added


def ui_add(ask: Ask, env: Mapping[str, str], tmux: Tmux, paths: Paths, pick: Pick | None = None,
           end: Callable[[int], bool] = end_session) -> str:
    """The A key. Returns a message for the status line; a failure here must never end the list."""
    if pick is not None:
        inside = {p.pane_id for p in tmux.panes(paths.tmux_session)}
        projects = paths.sessions_dir.parent / "projects"  # ~/.claude/sessions sits beside ~/.claude/projects
        outside = with_titles(launcher.outside_sessions(load_sessions(paths.sessions_dir, paths.status_dir), inside), projects)
        # A session with no saved conversation yet (a fresh background one) has nothing to resume here.
        outside = [s for s in outside if has_conversation(projects, s.session_id)]
        choice = pick("Add to switcher", _labels(outside))
        if choice is None:
            return "cancelled"
        if choice < len(outside):
            s = outside[choice]
            state = state_of(s)
            if state != "idle" and not _yes(ask(f"{s.name} is {state}; end it anyway? (y/N): ")):
                return "cancelled"
            try:
                group = _ask_add_group(s.name, ask, pick, paths)
            except _Cancelled:
                return "cancelled"
            try:
                name = _adopt(s, env, tmux, paths, end, group)
            except (ValueError, TmuxError) as e:
                return str(e)
            _remember_group(paths, group)
            return f"moved {name} into the switcher"
    name = ask("new session name: ")
    folder = ask("folder (absolute or ~): ") if name else None
    if not name or not folder:
        return "cancelled"
    # The command-line fallback has no popup to choose with, so it adds without a group.
    try:
        group = _ask_add_group(name, ask, pick, paths) if pick is not None else None
    except _Cancelled:
        return "cancelled"
    try:
        _add(name, folder, env, tmux, paths, group)
    except (ValueError, TmuxError) as e:
        return str(e)
    if pick is not None:
        _remember_group(paths, group)
    return f"added {name}"


def _ask_add_group(name: str, ask: Ask, pick: Pick, paths: Paths) -> str | None:
    try:
        roster = Roster.load(paths.roster_file)
    except (OSError, ValueError):
        roster = Roster()  # the add itself reloads the roster and reports a bad one; the popup just offers fewer groups
    return _pick_group(f"Group for {name}", roster, pick, ask, Prefs.load(paths.prefs_file).last_group)


def ui_regroup(name: str, pick: Pick, ask: Ask, paths: Paths) -> str:
    """The G key. Like add and remove, it reports a failure instead of raising."""
    try:
        roster = Roster.load(paths.roster_file)
        entry = next((e for e in roster.entries if e.name == name), None)
        if entry is None:
            return f"no agent named {name}"
        group = _pick_group(f"Move {name} to group", roster, pick, ask, entry.group)
        roster.set_group(name, group)
        roster.save(paths.roster_file)
    except _Cancelled:
        return "cancelled"
    except (OSError, ValueError) as e:
        return str(e)
    return f"moved {name} to {group or 'Other'}"


def _yes(answer: str | None) -> bool:
    # "Y" and "yes" mean yes too: anything stricter cancels an answer the user meant, and says only "cancelled".
    return (answer or "").strip().lower() in ("y", "yes")


def ui_remove(name: str, ask: Ask, env: Mapping[str, str], tmux: Tmux, paths: Paths) -> str:
    """The X key, with the same rule: report, never raise."""
    if not _yes(ask(f"remove {name} and end its session? (y/N): ")):
        return "cancelled"
    try:
        _remove(name, env, tmux, paths)
    except (ValueError, TmuxError) as e:
        return str(e)
    except KeyError as e:
        return f"no agent named {e.args[0]}"
    return f"removed {name}"


def _run_ui(env: Mapping[str, str], tmux: Tmux, paths: Paths) -> None:
    from switcher.tui.app import Actions, SwitcherApp  # imported here so the chord commands never load Textual

    # Some shells export LINES and COLUMNS; a terminal library that trusts them never sees the pane resize.
    os.environ.pop("LINES", None)
    os.environ.pop("COLUMNS", None)
    actions = Actions(
        add=lambda ask, pick: ui_add(ask, env, tmux, paths, pick=pick),
        remove=lambda name, ask: ui_remove(name, ask, env, tmux, paths),
        regroup=lambda name, pick, ask: ui_regroup(name, pick, ask, paths),
        sleep=lambda sleeps, wakes: _sleep_round(sleeps, wakes, env, tmux, paths),
    )
    sleeps = "sleep" not in host.current().missing
    SwitcherApp(Poller(paths, tmux, sleeps=sleeps), tmux, paths, env.get("TMUX_PANE"), actions).run()


def stand_in_command(env: Mapping[str, str], session: str) -> Callable[[str], str]:
    """The command a sleeper's pane runs, built like the list's own so it runs this same switcher."""
    shell = host.current().shell
    return lambda name: shell.with_env({"SESSION_NAME": session},
                                       launcher.own_command(env.get("SWITCHER_UI_CMD"), ["asleep", name], shell))


def _sleep_round(sleeps: list[Session], wakes: dict[str, str], env: Mapping[str, str], tmux: Tmux, paths: Paths) -> None:
    base, normal = launcher.commands_from_env(env)
    entries = {e.name: e for e in Roster.load(paths.roster_file).entries}

    def cmd_for(name: str) -> str | None:
        e = entries.get(name)
        return None if e is None else (normal if e.permissions == "normal" else base)

    awake = AwakeFlags(paths.awake_file)

    def still_wanted(s: Session) -> bool:
        return tmux.slot_occupant(paths.tmux_session) != s.pane_id and not awake.is_awake(s.name, time.time())

    sleep_and_wake(tmux, SleepStore(paths.sleep_dir, paths.bridge_sessions_dir), sleeps, wakes, cmd_for,
                   stand_in_command(env, paths.tmux_session), paths.sessions_dir, still_wanted=still_wanted)


def _run_ctl(args: Sequence[str], tmux: Tmux, paths: Paths) -> int:
    if not args or args[0] not in _CTL:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        return _ctl_sub(args, tmux, paths)
    finally:
        poke(paths.wake_socket)  # even a failed chord may have changed what the list should show


def _ctl_sub(args: Sequence[str], tmux: Tmux, paths: Paths) -> int:
    poller = Poller(paths, tmux, persist=False)  # the list is the only writer of the Active file
    sub = args[0]
    committed = read_committed(paths.committed_file)  # chords count from here, not from a preview in the slot
    if sub == "prev-active":
        ctl.next_active(poller, tmux, -1, base=committed)
    elif sub == "next-active":
        ctl.next_active(poller, tmux, +1, base=committed)
    elif sub == "next-waiting":
        ctl.next_waiting(poller, tmux, base=committed)
    elif sub == "focus-list":
        ctl.focus_list(tmux, paths.tmux_session, paths.wake_socket)
    elif sub == "demote":
        ctl.demote_on_screen(poller, tmux, paths.wake_socket)
    elif len(args) != 2:
        print(USAGE, file=sys.stderr)
        return 2
    elif not ctl.select(poller, tmux, args[1]):
        print(f"no running session named {args[1]}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str], env: Mapping[str, str] = os.environ) -> int:
    args = list(argv)
    paths = default_paths(env)
    tmux = Tmux(socket=default_socket(env))
    session = paths.tmux_session
    cmd, rest = (args[0], args[1:]) if args else ("", [])
    try:
        if cmd == "up":
            base, normal = launcher.commands_from_env(env)
            # Not SWITCHER_BIN: the old switcher exported that into the tmux server, so every pane still carries it.
            ui_command = launcher.ui_command(session, env.get("SWITCHER_UI_CMD"))
            roster = Roster.load(paths.roster_file)
            live = load_sessions(paths.sessions_dir, paths.status_dir)
            for warning in launcher.up(tmux, roster, session, base, normal, ui_command=ui_command, live_sessions=live,
                                       sleep=SleepStore(paths.sleep_dir, paths.bridge_sessions_dir),
                                       stand_in=stand_in_command(env, session)):
                print(warning, file=sys.stderr)
            started = sum(1 for p in tmux.panes(session) if p.agent)
            print(f"{session} started with {started} agent{'' if started == 1 else 's'}")
            if not env.get("NO_ATTACH"):
                _attach(session, env)
        elif cmd == "attach":
            _attach(session, env)
        elif cmd == "down":
            launcher.down(tmux, session, keep_terminal="--keep-terminal" in rest, own_pane=env.get("TMUX_PANE"))
            print(f"{session} ended")
        elif cmd == "restart":
            launcher.restart_list(tmux, session)
            print(f"{session} list restarted; every agent kept running")
        elif cmd == "status":
            _status(tmux, session)
        elif cmd == "ui":
            _run_ui(env, tmux, paths)
        elif cmd == "placeholder" and not rest:
            _placeholder()
        elif cmd == "ctl":
            return _run_ctl(rest, tmux, paths)
        elif cmd == "add" and len(rest) == 2:
            _add(rest[0], rest[1], env, tmux, paths)
            print(f"added {rest[0]}")
        elif cmd == "remove" and len(rest) == 1:
            _remove(rest[0], env, tmux, paths)
            print(f"removed {rest[0]}")
        elif cmd == "setup" and (not rest or (len(rest) == 2 and rest[0] == "--seed-roster")):
            seed = Path(rest[1]) if rest else None
            if seed is not None and not seed.is_file():
                raise ValueError(f"no such roster file: {seed}")
            home = Path(env.get("HOME", Path.home()))
            setup(paths.roster_file, home, seed, ghostty=ghostty_in_use(home, env))
        elif cmd in ("--version", "version") and not rest:
            print(version())
        elif cmd == "asleep" and len(rest) == 1:
            from switcher import standin  # only the stand-in needs termios
            return standin.main(rest[0], paths, env)
        elif cmd == "awake" and "sleep" in host.current().missing:
            print(f"nothing to keep awake: {host.current().missing['sleep']}")
            return 0
        elif cmd == "awake":
            code, msg = run_awake(rest, env, tmux, paths, time.time())
            print(msg, file=sys.stdout if code == 0 else sys.stderr)
            return code
        else:
            print(USAGE, file=sys.stderr)
            return 2
    except (ValueError, TmuxError) as e:
        print(e, file=sys.stderr)
        return 1
    except KeyError as e:
        print(f"no agent named {e.args[0]}", file=sys.stderr)
        return 1
    return 0


def cli() -> None:
    sys.exit(main(sys.argv[1:]))


if __name__ == "__main__":
    cli()
