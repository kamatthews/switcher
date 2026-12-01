"""What a waiting agent is asking, and a desktop notification when one starts waiting. Stdlib only: no Textual."""
import re
import time
from typing import Callable, Iterable, Mapping

from switcher import host
from switcher.ordering import Row
from switcher.tmuxctl import Tmux

_HINT_MAX = 80
# Box-drawing and block characters: Claude draws its dialogs with them, and they hide the question's real start and end.
_FRAME = re.compile("[─-▟]")


def waiting_hint(screen_text: str) -> str | None:
    """The lowest line on the screen that reads as a question; the dialog Claude is waiting on sits at the bottom."""
    for line in reversed(screen_text.splitlines()):
        text = _FRAME.sub(" ", line).strip()
        if text.startswith("❯"):
            text = text[1:].strip()
        if text.endswith("?") and len(text) > 3:
            return text[:_HINT_MAX]
    return None


class HintCache:
    def __init__(self, tmux: Tmux, refresh_s: float = 2.0, clock: Callable[[], float] = time.monotonic) -> None:
        self._tmux, self._refresh_s, self._clock = tmux, refresh_s, clock
        self._seen: dict[str, tuple[float, str | None]] = {}  # pane id -> (when captured, hint)

    def hints(self, rows: Iterable[Row]) -> dict[str, str]:
        """name -> hint, for waiting rows with a pane. The list ticks fast; a capture is a process spawn, so reuse recent ones."""
        now = self._clock()
        waiting = [(r.session.name, r.session.pane_id) for r in rows if r.state == "waiting" and r.session.pane_id]
        # A pane that stopped waiting is forgotten, so its next question is read fresh rather than from an old screen.
        live = {pane for _, pane in waiting}
        self._seen = {p: v for p, v in self._seen.items() if p in live}
        out: dict[str, str] = {}
        for name, pane in waiting:
            cached = self._seen.get(pane)
            if cached is None or now - cached[0] >= self._refresh_s:
                cached = (now, waiting_hint(self._tmux.capture(pane)))
                self._seen[pane] = cached
            if cached[1] is not None:
                out[name] = cached[1]
        return out


class Notifier:
    def __init__(self, send: Callable[[str, str], None] | None = None) -> None:
        self._send = send or host.current().notify
        # Never pruned: a row that blinks out of the list and back must not be announced as newly waiting.
        self._states: dict[str, str] = {}
        self._primed = False

    def update(self, rows: Iterable[Row], committed: str | None, enabled: bool,
               hints: Mapping[str, str] | None = None) -> list[str]:
        """Names notified. States are recorded even when disabled, so switching it on does not replay old waits."""
        rows = list(rows)
        notified: list[str] = []
        if self._primed and enabled:
            for r in rows:
                pane = r.session.pane_id
                if r.state != "waiting" or self._states.get(r.session.name) == "waiting":
                    continue
                if pane is not None and pane == committed:
                    continue  # the agent on screen is already being looked at
                self._send(f"{r.session.name} is waiting", (hints or {}).get(r.session.name, ""))
                notified.append(r.session.name)
        self._states.update({r.session.name: r.state for r in rows})
        self._primed = True
        return notified
