"""Per-user list preferences (collapsed groups, notifications, last group) that survive a restart."""
import json
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Prefs:
    collapsed: set[str]
    notify: bool = True
    last_group: str | None = None

    @classmethod
    def load(cls, path: Path) -> "Prefs":
        """A missing or damaged file must never stop the list from starting, so every bad field falls back to its default."""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls(collapsed=set())
        if not isinstance(data, dict):
            return cls(collapsed=set())
        collapsed = data.get("collapsed")
        notify = data.get("notify")
        last_group = data.get("last_group")
        return cls(
            collapsed=set(collapsed) if isinstance(collapsed, list) and all(isinstance(n, str) for n in collapsed) else set(),
            notify=notify if isinstance(notify, bool) else True,
            last_group=last_group if isinstance(last_group, str) else None,
        )

    def save(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")  # per process, so two writers never share a temp file
        body = {"collapsed": sorted(self.collapsed), "notify": self.notify, "last_group": self.last_group}
        tmp.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
