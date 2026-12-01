"""The Active bucket: the handful of sessions the user is working with right now, kept in the order they see them."""
import json
import os
from pathlib import Path
from typing import Mapping

IDLE_TIMEOUT_S = 3600


class ActiveBucket:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._order: list[str] = []
        self._demoted_at: dict[str, float] = {}
        self._promoted_at: dict[str, float] = {}  # only for manual promotions: when the user pinned the session
        self._dirty = False
        self._load()

    @property
    def names(self) -> list[str]:
        return list(self._order)

    def _load(self) -> None:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        order = data.get("order")
        if isinstance(order, list) and all(isinstance(n, str) for n in order):
            self._order = order
        self._demoted_at = self._times(data.get("demoted_at"))
        self._promoted_at = self._times(data.get("promoted_at"))

    @staticmethod
    def _times(raw: object) -> dict[str, float]:
        if not isinstance(raw, dict):
            return {}
        return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, (int, float))}

    def promote(self, name: str, now: float | None = None) -> None:
        """Add to the bottom. Giving `now` marks a manual pin, which stays for an hour from then even if idle."""
        if now is not None:
            self._promoted_at[name] = now
            self._dirty = True
        if name not in self._order:
            self._order.append(name)
            self._dirty = True

    def note_activity(self, name: str, ts: float) -> bool:
        # Activity from before a manual demotion must not pull the session straight back in.
        if name in self._order or ts <= self._demoted_at.get(name, 0.0):
            return False
        self.promote(name)
        return True

    def demote(self, name: str, now: float) -> None:
        if name in self._order:
            self._order.remove(name)
        self._demoted_at[name] = now
        self._promoted_at.pop(name, None)
        self._dirty = True

    def move(self, name: str, delta: int) -> None:
        if name not in self._order:
            return
        i = self._order.index(name)
        j = max(0, min(len(self._order) - 1, i + delta))
        if i != j:
            self._order.insert(j, self._order.pop(i))
            self._dirty = True

    def expire(self, last_activity: Mapping[str, float], now: float) -> list[str]:
        def idle_since(n: str) -> float:
            return max(last_activity.get(n, 0.0), self._promoted_at.get(n, 0.0))

        gone = [n for n in self._order if now - idle_since(n) > IDLE_TIMEOUT_S]
        if gone:
            self._order = [n for n in self._order if n not in gone]
            for n in gone:
                self._promoted_at.pop(n, None)
            self._dirty = True
        return gone

    def save(self) -> None:
        if not self._dirty:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(f"{self._path.name}.{os.getpid()}.tmp")  # per process: a chord and the list can both save
        tmp.write_text(json.dumps({"order": self._order, "demoted_at": self._demoted_at, "promoted_at": self._promoted_at}), encoding="utf-8")
        os.replace(tmp, self._path)  # readers never see a half-written file
        self._dirty = False
