"""`switcher awake`: an agent tells the switcher not to put it to sleep for a while."""
import json
import os
import re
import time
from pathlib import Path
from typing import Mapping

from switcher.tmuxctl import Tmux

DEFAULT_S = 4 * 3600
_PART = re.compile(r"(\d+)([hms])")
_UNIT = {"h": 3600, "m": 60, "s": 1}


def parse_duration(text: str) -> float:
    parts = _PART.findall(text)
    if not parts or "".join(n + u for n, u in parts) != text:
        raise ValueError(f"not a duration: {text!r} (try 4h, 90m or 1h30m)")
    return float(sum(int(n) * _UNIT[u] for n, u in parts))


class AwakeFlags:
    """Each flag carries its own end time, so one an agent forgets to clear still runs out by itself."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _load(self) -> dict[str, float]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: float(v) for k, v in data.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}

    def _save(self, flags: dict[str, float], now: float) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({k: v for k, v in flags.items() if v > now}), encoding="utf-8")
        os.replace(tmp, self.path)

    def set(self, name: str, until: float, now: float | None = None) -> None:
        flags = self._load()
        flags[name] = until
        self._save(flags, time.time() if now is None else now)

    def clear(self, name: str, now: float | None = None) -> None:
        flags = self._load()
        flags.pop(name, None)
        self._save(flags, time.time() if now is None else now)

    def is_awake(self, name: str, now: float) -> bool:
        return self._load().get(name, 0.0) > now


def run_awake(args: list[str], env: Mapping[str, str], tmux: Tmux, paths, now: float) -> tuple[int, str]:
    pane_id = env.get("TMUX_PANE")
    name = next((p.agent for p in tmux.panes(paths.tmux_session) if pane_id and p.pane_id == pane_id and p.agent), None)
    if name is None:
        return 1, "not in the switcher; nothing to keep awake"
    flags = AwakeFlags(paths.awake_file)
    if args == ["off"]:
        flags.clear(name, now)
        return 0, f"{name} can sleep again"
    if len(args) > 1:
        return 2, "usage: switcher awake [DURATION|off]"
    try:
        seconds = parse_duration(args[0]) if args else DEFAULT_S
    except ValueError as e:
        return 2, str(e)
    until = now + seconds
    flags.set(name, until, now)
    return 0, f"{name} stays awake until {time.strftime('%H:%M', time.localtime(until))}"
