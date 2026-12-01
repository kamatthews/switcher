"""The list on the left. What it shows comes from view.py; this module draws it, handles keys and drives the slot."""
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult, ScreenStackError
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Input, Label, Static

from switcher import launcher
from switcher.attention import HintCache, Notifier
from switcher.ordering import Row, Snapshot
from switcher.prefs import Prefs
from switcher.roster import Roster
from switcher.slot import SlotState
from switcher.state import Paths, Poller
from switcher.tmuxctl import Tmux
from switcher.tui.dialogs import AskScreen, ConfirmScreen, PickScreen
from switcher.tui.look import (THEMES, Palette, agent_line, empty_lines, header_line, hint_line, keys_help, keys_line,
                               palette, title_line, usage_text)
from switcher.usage import Usage, read_usage, usage_lines
from switcher.view import (EMPTY_TEXT, ViewRow, after_leaving_active, build_view, cursor_index, next_agent, row_key,
                           row_text, selectable, step, window_start)
from switcher.wake import WakeListener

Ask = Callable[[str], str | None]  # shows a prompt; the typed text, or None if cancelled


class Pick(Protocol):
    """Shows a list of choices with the cursor on `initial`; the chosen index, or None if cancelled."""

    def __call__(self, title: str, labels: list[str], initial: int = 0) -> int | None: ...


@dataclass(frozen=True)
class _Gathered:
    """One refresh's results, read off the UI thread and handed back to it to draw."""
    snap: Snapshot | None
    error: str | None
    groups: dict[str, str | None] | None
    list_focused: bool
    hints: dict[str, str]
    sleeps: list = ()  # sessions to put to sleep, taken from the poller on the worker thread
    wakes: dict[str, str] | None = None  # sleeper name -> its pane, for the bridge asks that woke it


@dataclass
class Actions:
    add: Callable[[Ask, Pick], str]
    remove: Callable[[str, Ask], str]
    regroup: Callable[[str, Pick, Ask], str]
    # Puts agents to sleep and wakes the asked ones; blocks for seconds, so it runs on its own worker.
    sleep: Callable[[list, dict[str, str]], None] | None = None


FOOTER = "/ filter  A add  X remove  G group  D demote  ? keys"
FILTER_FOOTER = "⏎ open  esc clear"
KEYS = """\
IN THE LIST
↑ ↓  j k      move (the slot follows)
Enter         go to the agent
Esc           back to agent, or clear filter
Enter  Space  on a group: fold or unfold
/             filter by name, group, folder
p             pin / unpin in Active
D             done: demote out of Active
A  X          add, remove an agent
G             move it to another group
n             notifications on / off
?             this list

ANYWHERE (ctrl+super +, ctrl+shift +, or ctrl+b then)
↓             this list; again: next agent
← →           prev / next active
↑             next waiting, then to review
d             demote, show the next (ctrl+super only)

DOTS (Active and each group sort in this order)
orange        needs your input
violet        ready for review: finished, not seen yet
green         working
grey          done, and seen

IF THE LIST CLOSES (agents keep running)
NO_ATTACH=1 switcher up  rebuilds it
switcher restart  reloads it after an update"""

_WAKE_CHECK_S = 0.05
_USAGE_REFRESH_S = 5.0  # the limits move by the minute, so reading them on every tick would be wasted work
_WHEEL_LINES = 3  # one wheel notch, as most terminals scroll
_FIT_SETTLE_S = 0.2  # a drag-resize sends many sizes; refit the hidden windows once it stops


class AgentList(Widget, can_focus=True):
    """Draws the view as text. It keeps no state of its own, so a rebuild every tick cannot flicker or lose the cursor."""

    BINDINGS = [
        Binding("up,k", "move(-1)", show=False),
        Binding("down,j", "move(1)", show=False),
        Binding("enter", "activate(True)", show=False),
        Binding("space", "activate(False)", show=False),
        Binding("escape", "app.cancel", show=False),
        Binding("p", "app.pin", show=False),
        Binding("D", "app.demote", show=False),
        Binding("question_mark", "app.keys", show=False),
        Binding("A", "app.add", show=False),
        Binding("X", "app.remove", show=False),
        Binding("G", "app.regroup", show=False),
        Binding("slash", "app.filter", show=False),
        Binding("n", "app.toggle_notify", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.view: list[ViewRow] = []
        self.cursor = -1
        self.filter_text = ""  # so the drawn names can light up the match; not `query`, which Widget already has
        self._shown: list[int] = []  # the view index drawn on each screen line, for clicks
        self._top: int | None = None  # the first line the wheel scrolled to; None follows the cursor

    def show(self, view: list[ViewRow], cursor: int, query: str = "") -> None:
        if cursor != self.cursor:
            self._top = None  # moving the cursor brings it back on screen, wherever the wheel left the list
        self.view, self.cursor, self.filter_text = view, cursor, query
        self.refresh()

    def _palette(self) -> Palette:
        return palette(self.app.current_theme.dark)

    def _lines(self, width: int) -> list[tuple[str, Text, int]]:
        """Each screen line as (the plain words, the drawn line, its view index). The plain words are what tests and
        `visible_lines` read; the drawn line adds the rules, meters and colours. Spacer lines carry index -1."""
        pal = self._palette()
        agents = [v.row for v in self.view if v.kind == "agent" and v.row]
        show_meta = any(r.model != "?" for r in agents)
        model_w = max([5, *(len(r.model) for r in agents)])
        out: list[tuple[str, Text, int]] = []
        for i, v in enumerate(self.view):
            if v.kind == "header":
                if out and self.view[out[-1][2]].kind != "header":
                    out.append(("", Text(""), -1))  # a gap after a section's rows, none between folded headers
                arrow = "" if v.group is None else ("▸ " if v.collapsed else "▾ ")
                label, _, count = v.text.rpartition(" (")
                drawn = header_line(label, count.rstrip(")"), "▸" if v.collapsed else "▾", not v.collapsed, width, pal)
                out.append((f" {arrow}{v.text}", drawn, i))
            elif v.kind == "agent" and v.row:
                drawn = agent_line(v.row, width, show_meta, model_w, self.filter_text, pal)
                out.append((row_text(v.row, width, show_meta), drawn, i))
            elif v.kind == "hint":
                out.append((f"   ↳ {v.text}"[:width], hint_line(v.text, width, pal), i))
            else:
                for t in empty_lines(v.text, v.text == EMPTY_TEXT, width, self.size.height, pal):
                    out.append((t.plain, t, i))
        return out

    def _start(self, lines: list[tuple[str, Text, int]], top: int | None) -> int:
        at = next((n for n, (_, _, i) in enumerate(lines) if i == self.cursor), 0)
        return window_start(len(lines), self.size.height, at, top)

    def _window(self) -> list[tuple[str, Text, int]]:
        lines = self._lines(self.size.width)
        start = self._start(lines, self._top)
        return lines[start : start + self.size.height]

    def _wheel(self, delta: int) -> None:
        lines = self._lines(self.size.width)
        self._top = self._start(lines, self._start(lines, self._top) + delta)
        self.refresh()

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        event.stop()
        self._wheel(_WHEEL_LINES)

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.stop()
        self._wheel(-_WHEEL_LINES)

    def visible_lines(self) -> list[str]:
        """The words of each line on screen, not every glyph drawn: no rule fill, meters or colours."""
        return [text for text, _, _ in self._window()]

    def render(self) -> Text:
        shown = self._window()
        self._shown = [i for _, _, i in shown]
        band = self._palette().band
        out = Text(no_wrap=True, overflow="crop")
        for n, (_, drawn, i) in enumerate(shown):
            if n:
                out.append("\n")
            if i == self.cursor and i >= 0:
                # The band is the line's base style, so a filter match keeps its own background on top of it.
                line = Text(style=f"on {band}")
                line.append_text(drawn)
                line.pad_right(max(0, self.size.width - line.cell_len))
                drawn = line
            out.append_text(drawn)
        return out

    def action_move(self, delta: int) -> None:
        self.app.move(delta)  # type: ignore[attr-defined]

    def action_activate(self, enter: bool) -> None:
        self.app.activate(enter)  # type: ignore[attr-defined]

    def on_click(self, event: events.Click) -> None:
        if 0 <= event.y < len(self._shown):
            self.app.click(self._shown[event.y])  # type: ignore[attr-defined]


class FilterInput(Input):
    """The filter line. Up and down still move the list, so you can type and pick without leaving it."""

    BINDINGS = [
        Binding("up", "app.move(-1)", show=False),
        Binding("down", "app.move(1)", show=False),
        Binding("escape", "app.close_filter", show=False),
    ]


class KeysScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape,question_mark,q,enter", "close", show=False),
        Binding("down,j", "scroll(1)", show=False),
        Binding("up,k", "scroll(-1)", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(classes="popup"):
            yield Label("Keys", classes="popup-title")
            # The list scrolls inside a box that leaves room for the title, the hint and the border, so on a short
            # terminal "esc close" stays on screen instead of being cut off with the bottom of the list.
            body = VerticalScroll()
            body.styles.max_height = self._body_height()
            with body:
                # The box is at most 48 wide; its border and padding take 4 of those.
                yield Static(keys_help(KEYS, palette(self.app.current_theme.dark), min(48, self.app.size.width) - 4))
            yield Static(keys_line("esc close", 70, palette(self.app.current_theme.dark)), classes="popup-hint")

    def _body_height(self) -> int:
        return max(3, self.app.size.height - 8)

    def on_resize(self) -> None:
        self.query_one(VerticalScroll).styles.max_height = self._body_height()

    def action_scroll(self, lines: int) -> None:
        self.query_one(VerticalScroll).scroll_relative(y=lines, animate=False)

    def keys_text(self) -> str:
        return KEYS

    def action_close(self) -> None:
        self.dismiss(None)


class SwitcherApp(App, inherit_bindings=False):
    """Never quits on a key: it is the switcher's only list, and tmux restarts nothing if it ends."""

    ENABLE_COMMAND_PALETTE = False
    ESCAPE_TO_MINIMIZE = False
    CSS_PATH = Path(__file__).with_name("switcher.tcss")

    def __init__(self, poller: Poller, tmux: Tmux, paths: Paths, own_pane: str | None, actions: Actions,
                 tick_s: float = 1.0, preview_delay_s: float = 0.1, usage_s: float = _USAGE_REFRESH_S, *, notifier: Notifier | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        super().__init__()
        for theme in THEMES:
            self.register_theme(theme)
        self.theme = "switcher-dark"
        self._poller, self._tmux, self._paths, self._own_pane, self._actions = poller, tmux, paths, own_pane, actions
        self._tick_s, self._preview_delay_s, self._usage_s = tick_s, preview_delay_s, usage_s
        self._usage = Usage(None, None, None, None)
        self._slot = SlotState(paths.committed_file)
        self._prefs = Prefs.load(paths.prefs_file)
        self._hint_cache = HintCache(tmux)
        self._notifier = notifier or Notifier()
        self._clock = clock  # must be the poller's clock, or a pin is judged against a different "now" and expires at once
        self._wake: WakeListener | None = None
        self._snap: Snapshot | None = None
        self._groups: dict[str, str | None] = {}
        self._hints: dict[str, str] = {}
        self._view: list[ViewRow] = []
        self._cursor_key: str | None = None
        self._fallback = 0
        self._last_error: str | None = None
        self._preview_timer: Timer | None = None
        self._fit_timer: Timer | None = None
        self._fitted_size: tuple[int, int] | None = None
        self._notifying = False
        self._acting = False
        self._sleeping = False  # a sleep round is running; the poller keeps collecting wakes until it ends
        self._query = ""
        # The refresh runs on a worker thread so a busy machine never holds up a key press. One at a time; a request that
        # arrives while one runs is remembered and run straight after, so a pin or a chord is never lost.
        self._gathering = False
        self._gather_again = False
        self.refreshes = 0  # refreshes drawn so far; tests wait on it instead of sleeping
        self._bucket_lock = threading.Lock()  # the worker refreshes the Active bucket while pin and D edit it

    # --- what tests and the widget read ---

    @property
    def cursor_key(self) -> str | None:
        return self._cursor_key

    def list_lines(self) -> list[str]:
        """The words of each list line on screen, not every glyph drawn (see AgentList.visible_lines)."""
        return self.query_one(AgentList).visible_lines()

    def footer_text(self) -> str:
        return FOOTER

    def usage_lines(self) -> list[str]:
        return usage_lines(self._usage, self._clock(), self.size.width)

    # --- lifecycle ---

    def compose(self) -> ComposeResult:
        yield Static("", id="title")
        yield AgentList()
        yield FilterInput(placeholder="type to filter", id="filter")
        yield Static("", id="footer")
        yield Static("", id="usage")

    def on_mount(self) -> None:
        try:
            self._wake = WakeListener(self._paths.wake_socket)
        except OSError:
            self._wake = None  # a path too long for a socket, or no permission: the tick alone still keeps the list current
        self.query_one(AgentList).focus()
        self._tick()
        self._fit()
        self._refresh_usage()
        self.set_interval(self._tick_s, self._tick)
        self.set_interval(self._usage_s, self._refresh_usage)
        if self._wake is not None:
            self.set_interval(_WAKE_CHECK_S, self._check_wake)

    def on_unmount(self) -> None:
        if self._wake is not None:
            self._wake.close()

    def on_resize(self, event: events.Resize) -> None:
        self._show_usage()  # the lines are cut to the width, so a resize needs a redraw
        self._show_chrome()
        if (event.size.width, event.size.height) == self._fitted_size:
            return
        if self._fit_timer is not None:
            self._fit_timer.stop()
        self._fit_timer = self.set_timer(_FIT_SETTLE_S, self._fit)

    def _fit(self) -> None:
        self._fitted_size = (self.size.width, self.size.height)
        self._tmux.fit_windows(self._paths.tmux_session)

    def _refresh_usage(self) -> None:
        try:
            self._usage = read_usage(self._paths.status_dir, self._paths.claude_json)
        except Exception:  # noqa: BLE001 (a footer line must never take the list down)
            return
        self._show_usage()

    def _show_usage(self) -> None:
        # Text, not a string: an organisation name with square brackets would otherwise be read as markup.
        pal = palette(self.current_theme.dark)
        self.query_one("#usage", Static).update(usage_text(self._usage, self._clock(), self.size.width, pal))

    def _show_chrome(self) -> None:
        """The title line and the key line, which change with the width, the counts and whether the filter is open."""
        pal, width = palette(self.current_theme.dark), self.size.width
        rows = [] if self._snap is None else [*self._snap.active, *self._snap.roster]
        waiting = sum(r.state == "waiting" for r in rows)
        review = sum(r.state == "review" for r in rows)
        shown = len(selectable(self._view)) if self._query else None
        self.query_one("#title", Static).update(title_line(len(rows), waiting, shown, width, pal, review=review))
        filtering = self.query_one(FilterInput).display
        self.query_one("#footer", Static).update(keys_line(FILTER_FOOTER if filtering else FOOTER, width, pal))

    def watch_theme(self) -> None:
        # The rows and lines are drawn with fixed colours picked for a dark or a light theme, so a switch redraws them.
        try:
            self._show_usage()
            self._show_chrome()
            self.query_one(AgentList).refresh()
        except (NoMatches, ScreenStackError):
            pass  # set before the widgets exist; compose draws them in the right colours anyway

    def _check_wake(self) -> None:
        if self._wake is None:
            return
        requests = self._wake.take()
        for words in requests:
            self._chord(words)
        if requests:
            self._tick()

    def _chord(self, words: str) -> None:
        """A chord's request. `switcher ctl` runs in its own process, so what changes the list's own state comes here."""
        verb, _, name = words.partition(" ")
        if words == "down":
            key = next_agent(self._view, self._cursor_key, +1)
            if key is not None and key != self._cursor_key:
                self._cursor_key = key
                self._rebuild()
                self._schedule_preview()
        elif words == "demote":
            self.action_demote()
        elif verb == "demote" and name:
            if self._demote(name):
                self._save_active()  # the chord has already put the next agent on screen; the cursor follows it there

    # --- one refresh ---

    def _tick(self) -> None:
        if self._gathering:
            self._gather_again = True
            return
        self._gathering = True
        self.run_worker(self._gather_and_apply, thread=True, group="tick", exit_on_error=False)

    def _gather_and_apply(self) -> None:
        try:
            result = self._gather()
        except Exception as e:  # noqa: BLE001 (the list must outlive any one odd file or tmux hiccup)
            result = _Gathered(None, f"switcher: {e}", None, True, {})
        try:
            self.call_from_thread(self._apply, result)
        except RuntimeError:
            self._gathering = False  # the app is shutting down; nothing left to draw on

    def _gather(self) -> _Gathered:
        """Everything that waits on tmux or the disk. Runs on the worker thread, so it must not touch any widget."""
        if self._own_pane is not None:
            launcher.refill_slot(self._tmux, self._paths.tmux_session, self._own_pane)
        try:
            with self._bucket_lock:
                snap = self._poller.refresh()
        except Exception as e:  # noqa: BLE001 (the list must outlive any one odd file or tmux hiccup)
            return _Gathered(None, f"switcher: {e}", None, True, {})
        try:
            groups: dict[str, str | None] | None = {e.name: e.group for e in Roster.load(self._paths.roster_file).entries}
        except (OSError, ValueError):
            groups = None  # a roster being rewritten or hand-edited badly: keep the last good groups
        list_focused = self._own_pane is None or self._tmux.has_focus(self._own_pane)
        rows = [*snap.active, *snap.roster]
        hints = self._hint_cache.hints(rows)
        sleeps, wakes = self._take_sleep_work(rows)
        return _Gathered(snap, None, groups, list_focused, hints, sleeps, wakes)

    def _take_sleep_work(self, rows: list[Row]) -> tuple[list, dict[str, str] | None]:
        """On the worker thread, straight after the refresh that found them, so no other refresh can change them."""
        if self._actions.sleep is None or self._sleeping:
            return [], None
        panes = {r.session.name: r.session.pane_id for r in rows if r.state == "asleep" and r.session.pane_id}
        wakes = {n: panes[n] for n in self._poller.pending_wakes if n in panes}
        sleeps = list(self._poller.pending_sleeps)
        if not sleeps and not wakes:
            return [], None
        self._sleeping = True
        return sleeps, wakes

    def _apply(self, g: _Gathered) -> None:
        self._gathering = False
        self.refreshes += 1
        if self._gather_again:
            self._gather_again = False
            self._tick()
        if g.snap is None:
            if g.error != self._last_error:  # once, not on every refresh
                self._tmux.message(g.error or "switcher: refresh failed")
                self._last_error = g.error
            return
        self._last_error = None
        if g.groups is not None:
            self._groups = g.groups
        rows = [*g.snap.active, *g.snap.roster]
        occupant = next((r.session.pane_id for r in rows if r.in_slot), None)
        try:
            self._slot.sync(occupant, g.list_focused)
        except OSError:
            pass  # the cache dir is unwritable; the committed agent is still remembered in memory
        self._snap = g.snap
        self._hints = g.hints
        self._rebuild(follow_committed=not g.list_focused)
        self._notify(rows)
        if g.wakes is not None:
            self._run_sleep_work(list(g.sleeps), g.wakes)

    def _run_sleep_work(self, sleeps: list, wakes: dict[str, str]) -> None:
        work_fn = self._actions.sleep
        assert work_fn is not None

        def work() -> None:
            try:
                work_fn(sleeps, wakes)
            finally:
                self._sleeping = False
                try:
                    self.call_from_thread(self._tick)  # show the new moons, or the woken agent, straight away
                except RuntimeError:
                    pass

        self.run_worker(work, thread=True, group="sleep", exit_on_error=False)

    def _rebuild(self, follow_committed: bool = False) -> None:
        if self._snap is None:
            return
        self._view = build_view(self._snap, self._groups, self._prefs.collapsed, query=self._query, hints=self._hints)
        if follow_committed:
            self._cursor_key = self._key_of_pane(self._slot.committed) or self._cursor_key
        at = cursor_index(self._view, self._cursor_key, self._fallback)
        self._cursor_key = row_key(self._view[at]) if at >= 0 else None
        self._fallback = max(at, 0)
        self.query_one(AgentList).show(self._view, at, self._query)
        self._show_chrome()

    def _key_of_pane(self, pane: str | None) -> str | None:
        if pane is None:
            return None
        for v in self._view:
            if v.kind == "agent" and v.row and v.row.session.pane_id == pane:
                return row_key(v)
        return None

    def _notify(self, rows: list[Row]) -> None:
        # notify-send can block for seconds, so it runs off the UI thread; one at a time, as Notifier is not thread-safe.
        if self._notifying:
            return
        self._notifying = True
        committed, enabled, hints = self._slot.committed, self._prefs.notify, dict(self._hints)

        def work() -> None:
            try:
                self._notifier.update(rows, committed, enabled, hints)
            finally:
                self._notifying = False

        self.run_worker(work, thread=True, group="notify", exit_on_error=False)

    # --- the cursor and the slot ---

    def _cursor_row(self) -> ViewRow | None:
        at = cursor_index(self._view, self._cursor_key, self._fallback)
        return self._view[at] if at >= 0 and row_key(self._view[at]) == self._cursor_key else None

    def move(self, delta: int) -> None:
        key = step(self._view, self._cursor_key, delta)
        if key is None or key == self._cursor_key:
            return
        self._cursor_key = key
        self._rebuild()
        self._schedule_preview()

    def action_move(self, delta: int) -> None:
        self.move(delta)

    def _schedule_preview(self) -> None:
        # Only a move you make previews: a reorder on a tick must never swap panes under you.
        self._stop_preview()
        self._preview_timer = self.set_timer(self._preview_delay_s, self._preview)

    def _stop_preview(self) -> None:
        if self._preview_timer is not None:
            self._preview_timer.stop()
            self._preview_timer = None

    def _preview(self) -> None:
        self._preview_timer = None
        if self._own_pane is not None and not self._tmux.has_focus(self._own_pane):
            return  # you left the list (a chord, or a click in the slot) before the cursor settled
        v = self._cursor_row()
        if v is None or v.kind != "agent" or v.row is None or v.row.session.pane_id is None:
            return
        target = self._slot.preview_target(v.row.session.pane_id, self._tmux.slot_occupant(self._paths.tmux_session))
        if target is not None:
            self._tmux.swap_into_slot(self._paths.tmux_session, target)

    def activate(self, enter: bool) -> None:
        v = self._cursor_row()
        if v is None:
            return
        if v.kind == "header" and v.group is not None:
            self._toggle(v.group)
        elif enter and v.kind == "agent" and v.row is not None:
            self._commit(v.row)

    def click(self, index: int) -> None:
        if not 0 <= index < len(self._view):
            return
        key = row_key(self._view[index])
        if key is None:
            return
        self._cursor_key = key
        self._rebuild()
        self.activate(enter=True)

    def _toggle(self, group: str) -> None:
        self._prefs.collapsed ^= {group}
        self._save_prefs()
        self._rebuild()

    def _commit(self, row: Row) -> None:
        self._stop_preview()
        pane, session = row.session.pane_id, self._paths.tmux_session
        if pane is None:
            self._tmux.message(f"{row.session.name}: its pane is gone")
            return
        if pane != self._tmux.slot_occupant(session) and not self._tmux.swap_into_slot(session, pane):
            self._tmux.message(f"{row.session.name}: its pane is gone")
            return
        self._tmux.focus(pane)
        try:
            self._slot.commit(pane)
        except OSError:
            pass  # remembered in memory; the chords fall back to the slot's occupant

    def action_cancel(self) -> None:
        """Esc: put the agent you were in back in the slot and go to it. With a filter open, Esc only clears it."""
        if self._query or self.query_one(FilterInput).display:
            self.action_close_filter()
            return
        self._stop_preview()
        session = self._paths.tmux_session
        occupant = self._tmux.slot_occupant(session)
        committed = self._slot.committed
        target = self._slot.cancel_target({p.pane_id for p in self._tmux.panes(session)}, occupant)
        if target is not None and self._tmux.swap_into_slot(session, target):
            self._tmux.focus(target)
        elif committed is not None and committed == occupant:
            self._tmux.focus(committed)  # nothing to swap back, but Esc still means "back to that agent"
        else:
            return  # no committed agent, or its pane is gone: stay in the list rather than guess
        self._cursor_key = self._key_of_pane(committed) or self._cursor_key
        self._rebuild()

    def action_pin(self) -> None:
        v = self._cursor_row()
        if v is None or v.kind != "agent" or v.row is None:
            return
        bucket, name = self._poller.bucket, v.row.session.name
        with self._bucket_lock:
            if name in bucket.names:
                bucket.demote(name, self._clock())
            else:
                bucket.promote(name, self._clock())  # pinned: kept for an hour even if it has been idle for days
        self._save_active()

    def action_demote(self) -> None:
        # Unlike p this never pins, so pressing it on a row that is already out of Active is harmless.
        v = self._cursor_row()
        if v is None or v.kind != "agent" or v.row is None:
            return
        if not self._demote(v.row.session.name):
            return
        nxt = after_leaving_active(self._view, self._cursor_key)
        if nxt is not None:
            self._cursor_key = nxt
            self._rebuild()
            self._schedule_preview()
        self._save_active()

    def _demote(self, name: str) -> bool:
        """Out of Active until the agent does new work, and counted as seen: D means done with it, so it must not keep a
        ready-for-review dot. False when it was not in Active."""
        poller = self._poller
        rows = [] if self._snap is None else [*self._snap.active, *self._snap.roster]
        with self._bucket_lock:  # the worker updates the bucket and the review marks under this lock too
            if name not in poller.bucket.names:
                return False
            poller.bucket.demote(name, self._clock())
            for r in rows:
                if r.session.name == name:
                    poller.review.seen(r.session.session_id)
        return True

    def _save_active(self) -> None:
        try:
            with self._bucket_lock:
                self._poller.bucket.save()
        except OSError as e:
            self._tmux.message(f"switcher: could not save Active: {e}")
        self._tick()

    def action_keys(self) -> None:
        self.push_screen(KeysScreen())

    def action_toggle_notify(self) -> None:
        self._prefs.notify = not self._prefs.notify
        self._save_prefs()
        self._tmux.message(f"notifications {'on' if self._prefs.notify else 'off'}")

    def _save_prefs(self) -> None:
        try:
            self._prefs.save(self._paths.prefs_file)
        except OSError as e:
            self._tmux.message(f"switcher: could not save preferences: {e}")

    # --- the filter ---

    def action_filter(self) -> None:
        line = self.query_one(FilterInput)
        line.display = True
        line.focus()
        self._show_chrome()

    def action_close_filter(self) -> None:
        line = self.query_one(FilterInput)
        line.value = ""  # its Changed message arrives later; _query is cleared here so the list redraws at once
        line.display = False
        self._query = ""
        self.query_one(AgentList).focus()
        self._rebuild()

    @on(Input.Changed, "#filter")
    def _filter_changed(self, event: Input.Changed) -> None:
        if event.value == self._query:
            return
        before = self._cursor_key
        self._query = event.value
        self._rebuild()
        v = self._cursor_row()
        if v is None or v.kind != "agent":
            # Land on the first match, not on a header, so Enter opens an agent rather than folding a group.
            first = next((row_key(r) for r in self._view if r.kind == "agent"), None)
            if first is not None:
                self._cursor_key = first
                self._rebuild()
        if self._cursor_key != before:
            self._schedule_preview()

    @on(Input.Submitted, "#filter")
    def _filter_submitted(self, event: Input.Submitted) -> None:
        v = self._cursor_row()
        self.activate(enter=True)
        if v is not None and v.kind == "agent":
            self.action_close_filter()

    # --- add, remove, regroup ---

    def _ask(self, label: str) -> str | None:
        # The actions are shared with the command line, so a yes/no question is told apart by the (y/N) it ends with.
        screen = ConfirmScreen(label) if label.rstrip().endswith("(y/N):") else AskScreen(label)
        return self.call_from_thread(self.push_screen, screen, wait_for_dismiss=True)

    def _pick(self, title: str, labels: list[str], initial: int = 0) -> int | None:
        return self.call_from_thread(self.push_screen, PickScreen(title, labels, initial), wait_for_dismiss=True)

    def _run_action(self, act: Callable[[], str]) -> None:
        # The actions are plain blocking functions shared with the command line, so they run in a thread and
        # reach the screen through call_from_thread.
        if self._acting:
            return
        self._acting = True

        def work() -> None:
            try:
                message = act()
            except Exception as e:  # noqa: BLE001 (a failed add or remove must never take the list down)
                message = f"switcher: {e}"
            finally:
                self._acting = False
            if message:
                self._tmux.message(message)
            self.call_from_thread(self._after_action)

        self.run_worker(work, thread=True, group="action", exit_on_error=False)

    def _after_action(self) -> None:
        # The add saves the last group into the same prefs file; take it, or the next save here would write it back out.
        self._prefs.last_group = Prefs.load(self._paths.prefs_file).last_group
        self._tick()

    def _cursor_agent(self) -> str | None:
        """The roster name of the agent under the cursor. The row shows Claude's title for the session, which for an
        agent brought in with A is its conversation's /rename title and can differ; the pane's @agent is the roster name."""
        v = self._cursor_row()
        if v is None or v.kind != "agent" or v.row is None:
            return None
        pane = v.row.session.pane_id
        agent = next((p.agent for p in self._tmux.panes(self._paths.tmux_session) if p.pane_id == pane and p.agent), None)
        return agent or v.row.session.name

    def action_add(self) -> None:
        self._run_action(lambda: self._actions.add(self._ask, self._pick))

    def action_remove(self) -> None:
        name = self._cursor_agent()
        if name is not None:
            self._run_action(lambda: self._actions.remove(name, self._ask))

    def action_regroup(self) -> None:
        name = self._cursor_agent()
        if name is not None:
            self._run_action(lambda: self._actions.regroup(name, self._pick, self._ask))
