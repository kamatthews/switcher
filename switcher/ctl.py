"""What the keyboard chords do: move the slot between sessions without leaving the conversation you are in."""
from pathlib import Path
from typing import Sequence

from switcher.ordering import Row
from switcher.slot import write_committed
from switcher.state import Poller
from switcher.tmuxctl import Tmux
from switcher.wake import poke


def show(poller: Poller, tmux: Tmux, row: Row) -> bool:
    """Put the row's session in the slot and focus it. False when its pane is gone."""
    pane = row.session.pane_id
    if pane is None:
        return False
    if row.in_slot or tmux.swap_into_slot(poller.paths.tmux_session, pane):
        tmux.focus(pane)
        try:
            write_committed(poller.paths.committed_file, pane)
        except OSError:
            pass  # the agent is shown either way; the list records it on its next tick
        return True
    return False


def _first_that_shows(poller: Poller, tmux: Tmux, candidates: Sequence[Row]) -> bool:
    return any(show(poller, tmux, r) for r in candidates)


def _rotated(rows: list[Row], step: int, base: str | None = None) -> list[Row]:
    """Rows in the order to try them: the one after the start first, wrapping, the start's own row last.

    The start is the committed agent's row (`base`, a pane id) so a preview in the slot does not move the count;
    without a matching base it is the slot's occupant. With neither the order simply starts at the top.
    """
    here = next((i for i, r in enumerate(rows) if base is not None and r.session.pane_id == base), None)
    if here is None:
        here = next((i for i, r in enumerate(rows) if r.in_slot), None)
    if here is None:
        return rows
    return [rows[(here + step * k) % len(rows)] for k in range(1, len(rows) + 1)]


def next_active(poller: Poller, tmux: Tmux, step: int, base: str | None = None) -> None:
    rows = [r for r in poller.refresh().active if r.session.pane_id]
    if not rows or not _first_that_shows(poller, tmux, _rotated(rows, step, base)):
        tmux.message("no active sessions")


def next_waiting(poller: Poller, tmux: Tmux, base: str | None = None) -> None:
    snap = poller.refresh()
    # Everything that wants you: needs input before ready for review, and the longest kept waiting first in each.
    # The agent you are on stays in the order even once seen, so the next press carries on past it, not from the top.
    rank = {"waiting": 0, "review": 1}
    rows = [r for r in [*snap.active, *snap.roster] if r.session.pane_id]
    here = next((r for r in rows if base is not None and r.session.pane_id == base), None) or \
        next((r for r in rows if r.in_slot), None)
    order = sorted((r for r in rows if r.state in rank or r is here),
                   key=lambda r: (rank.get(r.state, 1), -r.since, r.session.name))
    waiting = [r for r in _rotated(order, +1, base) if r.state in rank]
    if not waiting or not _first_that_shows(poller, tmux, waiting):
        tmux.message("nothing waiting or to review")


def demote_on_screen(poller: Poller, tmux: Tmux, wake_socket: Path) -> None:
    """Demote the agent on screen and show the next Active one, so a triage can run from inside the conversations.

    The list owns the Active file, so it does the demoting; in the list itself the chord is simply D.
    """
    if any(p.role == "list" and tmux.has_focus(p.pane_id) for p in tmux.panes(poller.paths.tmux_session)):
        poke(wake_socket, "demote")
        return
    snap = poller.refresh()
    on_screen = next((r for r in [*snap.active, *snap.roster] if r.in_slot), None)
    if on_screen is None:
        tmux.message("no agent on screen")
        return
    rows = [r for r in snap.active if r.session.pane_id]
    if on_screen not in rows:
        tmux.message(f"{on_screen.session.name} is not in Active")
        return
    if not poke(wake_socket, f"demote {on_screen.session.name}"):
        tmux.message("the switcher list is not running")
        return
    at = rows.index(on_screen)
    _first_that_shows(poller, tmux, rows[at + 1:] + rows[:at][::-1])


def select(poller: Poller, tmux: Tmux, name: str) -> bool:
    snap = poller.refresh()
    row = next((r for r in [*snap.active, *snap.roster] if r.session.name == name and r.session.pane_id), None)
    return row is not None and show(poller, tmux, row)


def focus_list(tmux: Tmux, session: str, wake_socket: Path) -> None:
    """Go to the list, or when already there, move it down one agent. The list owns its cursor, so it is asked to."""
    for p in tmux.panes(session):
        if p.role == "list":
            if tmux.has_focus(p.pane_id):
                poke(wake_socket, "down")
            else:
                tmux.focus(p.pane_id)
            return
