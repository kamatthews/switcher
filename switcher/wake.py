"""The channel a chord uses to wake the list at once. Stdlib only: `switcher ctl` must never import Textual.

What the channel is made of differs by system (a Unix datagram socket, or a localhost port on Windows), so both ends
come from the host.
"""
from pathlib import Path

from switcher import host


class WakeListener:
    def __init__(self, path: Path) -> None:
        self._path = path
        # A file left by a crashed list would make bind() fail with "address in use".
        path.unlink(missing_ok=True)
        self._sock = host.current().wake_bind(path)

    def drain(self) -> bool:
        """True if at least one poke was waiting. Reads until empty so many pokes count as one wake-up."""
        return bool(self.take())

    def take(self) -> list[str]:
        """Every message waiting, in order: a plain poke is "", a chord's request is its words."""
        got: list[str] = []
        while True:
            try:
                data = self._sock.recv(4096)
            except BlockingIOError:
                return got
            except OSError:
                return got  # a closed or broken socket must never take the list down
            got.append(data.decode(errors="replace").strip("\0"))

    def close(self) -> None:
        self._sock.close()
        self._path.unlink(missing_ok=True)


def poke(path: Path, command: str = "") -> bool:
    """Wake the list, with a request for it when `command` is given. False when nothing was listening.

    A missing list, a full buffer or a bad path are all fine for a plain poke: the list's own tick catches up.
    """
    return host.current().wake_send(path, command.encode() or b"\0")
