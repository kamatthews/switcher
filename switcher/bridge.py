"""Follow bridge's message log so a message can promote the sessions it touches."""
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# The log grows forever, so the first read only looks at its recent end.
_FIRST_READ_BYTES = 256 * 1024


@dataclass(frozen=True)
class BridgeEvent:
    ts: float
    sender: str
    recipients: tuple[str, ...]
    intent: str = ""  # ASK, FYI or DONE
    wake: str | None = None  # bridge 0.4's subscription id on a wake notice: it wakes its one addressee, though an FYI


def _name(identity: str) -> str:
    # Bridge identities look like "alice/web-platform"; the part after the slash is the session's /rename title.
    return identity.split("/", 1)[-1]


def _parse(raw: bytes, since: float) -> BridgeEvent | None:
    try:
        rec = json.loads(raw)
        ts = datetime.fromisoformat(rec["ts"]).timestamp()
        sender = _name(rec["from"])
        recipients = tuple(_name(r) for r in rec["to"])
        intent = rec.get("intent") if isinstance(rec.get("intent"), str) else ""
        wake = rec["wake"] if isinstance(rec.get("wake"), str) and rec["wake"] else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return BridgeEvent(ts, sender, recipients, intent, wake) if ts >= since else None


class BridgeTail:
    def __init__(self, log_path: Path, since: float = 0.0) -> None:
        self._path = Path(log_path)
        self._since = since
        self._offset: int | None = None
        self._partial = b""

    def poll(self) -> list[BridgeEvent]:
        """Complete lines added since the last call."""
        try:
            size = self._path.stat().st_size
        except OSError:
            return []
        drop_first = False
        if self._offset is None:
            start = max(0, size - _FIRST_READ_BYTES)
            drop_first = start > 0  # the window usually begins in the middle of a line
            self._partial = b""
        elif size < self._offset:  # the log was truncated or rotated
            start, self._partial = 0, b""
        else:
            start = self._offset
        try:
            with open(self._path, "rb") as f:
                f.seek(start)
                data = f.read(size - start)
        except OSError:
            return []
        self._offset = start + len(data)
        *lines, self._partial = (self._partial + data).split(b"\n")
        if drop_first and lines:
            lines = lines[1:]
        return [ev for ev in (_parse(ln, self._since) for ln in lines if ln.strip()) if ev]
