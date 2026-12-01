"""Which idle agents finished a turn you have not looked at yet: "ready for review", as the Claude mobile app says.

Claude Code only reports idle, busy or waiting, so the list remembers what it saw: an agent seen mid-turn that is now
idle, and has not been shown in the slot since, is ready for review. Stdlib only, like everything a chord loads.
"""
import json
import os
import time
from pathlib import Path
from typing import Mapping

FORGET_AFTER_S = 86400  # a session gone this long is forgotten, so the file does not grow forever
_RESTAMP_S = 3600  # how stale a live session's saved stamp may get before it is written again


class ReviewMarks:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        # session id -> (mark, last seen live, to the hour). "working": mid-turn when last seen; "review": finished
        # since you looked.
        self._marks: dict[str, tuple[str, float]] = {}
        self._dirty = False
        self._seen_at: dict[str, float] = {}  # memory only: losing it on a restart lets an agent sleep early, not wrongly
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for sid, v in data.items():
            if isinstance(v, list) and len(v) == 2 and v[0] in ("working", "review") and isinstance(v[1], (int, float)):
                self._marks[sid] = (v[0], float(v[1]))

    def update(self, states: Mapping[str, str], shown: str | None, now: float) -> set[str]:
        """`states` maps session id to "waiting", "working" or "idle"; `shown` is the one in the slot, preview or not.
        Returns the ids ready for review. An agent first seen idle has nothing new, so a fresh start flags nothing."""
        for sid, state in states.items():
            old, at = self._marks.get(sid, (None, 0.0))
            if state != "idle":
                new: str | None = "working"
            elif sid == shown or old is None:
                if sid == shown:
                    self._seen_at[sid] = now
                new = None  # being looked at, or never seen mid-turn
            else:
                new = "review"
            if new is None:
                if self._marks.pop(sid, None) is not None:
                    self._dirty = True
                continue
            # The stamp moves on a change, or hourly: often enough to prune by, rarely enough not to write every tick.
            stamp = at if new == old and now - at <= _RESTAMP_S else now
            if (new, stamp) != (old, at):
                self._dirty = True
            self._marks[sid] = (new, stamp)
        for sid in [s for s, (_, at) in self._marks.items() if s not in states and now - at > FORGET_AFTER_S]:
            del self._marks[sid]
            self._dirty = True
        return {sid for sid, (mark, _) in self._marks.items() if mark == "review" and sid in states}

    def seen(self, sid: str, now: float | None = None) -> None:
        """Count it as looked at, as when it is demoted: you are done with it."""
        self._seen_at[sid] = time.time() if now is None else now
        if self._marks.get(sid, ("", 0.0))[0] == "review":
            del self._marks[sid]
            self._dirty = True

    def seen_at(self, sid: str) -> float | None:
        """When it was last shown or marked seen by this list, so sleep counts from when you saw its result."""
        return self._seen_at.get(sid)

    def mark(self, sid: str) -> str | None:
        return self._marks.get(sid, (None, 0.0))[0]

    def save(self) -> None:
        if not self._dirty:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(f"{self._path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({sid: [mark, at] for sid, (mark, at) in self._marks.items()}), encoding="utf-8")
        os.replace(tmp, self._path)  # readers never see a half-written file
        self._dirty = False
