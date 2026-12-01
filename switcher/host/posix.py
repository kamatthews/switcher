"""What Linux and macOS share."""
import os
import socket
from pathlib import Path
from typing import NoReturn, Sequence, TextIO

ALL_CHORD_GROUPS = frozenset({"direct", "prefix", "shift"})


def attach(argv: Sequence[str], title: str) -> NoReturn:
    # The multiplexer replaces this process, so no extra process sits between the terminal and it.
    os.execvp(argv[0], list(argv))


def wake_bind(path: Path) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        sock.bind(str(path))
    except OSError:
        sock.close()
        raise
    return sock


def wake_send(path: Path, data: bytes) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(data, str(path))
    except OSError:
        return False  # no socket there, or nobody bound to it
    return True


def prefix_key_advice(out: TextIO) -> None:
    print("\nSwitcher chords: ctrl+b then an arrow works in any terminal, with no setup.", file=out)
