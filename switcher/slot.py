"""Which agent you are "in" versus which one the list is only previewing in the slot.

The list writes the committed file, and so does a chord once it has shown an agent: the next chord must count from
there even if it comes before the list wakes. Both writes replace the file whole, so a reader never sees half of one.
"""
import json
import os
from pathlib import Path
from typing import AbstractSet


def read_committed(path: Path) -> str | None:
    """The committed pane id, or None when the file is missing or not what the list wrote."""
    try:
        pane = json.loads(Path(path).read_text(encoding="utf-8")).get("pane")
    except (OSError, ValueError, AttributeError):
        return None
    return pane if isinstance(pane, str) else None


def write_committed(path: Path, pane: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")  # per process, so two writers never share a temp file
    tmp.write_text(json.dumps({"pane": pane}) + "\n", encoding="utf-8")
    os.replace(tmp, path)


class SlotState:
    def __init__(self, committed_file: Path) -> None:
        self._file = Path(committed_file)
        self.committed: str | None = read_committed(self._file)

    def sync(self, occupant: str | None, list_focused: bool) -> None:
        """Outside the list you are in whatever sits in the slot; inside it the slot may just be a preview."""
        if not list_focused and occupant is not None:
            self.commit(occupant)

    def preview_target(self, pane: str, occupant: str | None) -> str | None:
        return None if pane == occupant else pane

    def cancel_target(self, live_panes: AbstractSet[str], occupant: str | None) -> str | None:
        """The pane to swap back in, or None when there is nothing to do (no committed agent, it is gone, or it is shown)."""
        if self.committed is None or self.committed not in live_panes or self.committed == occupant:
            return None
        return self.committed

    def commit(self, pane: str) -> None:
        if pane == self.committed:
            return
        self.committed = pane
        write_committed(self._file, pane)
