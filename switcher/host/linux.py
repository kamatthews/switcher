"""Linux."""
import subprocess
from pathlib import Path
from typing import TextIO

from switcher.host import posix
from switcher.host.api import Host
from switcher.host.sh import Sh


class ProcProcesses:
    """Reads /proc when asked, so a snapshot costs nothing to make and each answer is as fresh as the question."""

    def __init__(self, proc: Path = Path("/proc")) -> None:
        self._proc = Path(proc)

    def _stat(self, pid: int) -> list[str] | None:
        try:
            stat = (self._proc / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        # The name in brackets may hold spaces and brackets of its own, so the fields are counted from the last ")".
        return stat[stat.rindex(")") + 2:].split() if ")" in stat else None

    def alive(self, pid: int) -> bool:
        fields = self._stat(pid)
        return bool(fields) and fields[0] != "Z"

    def parent(self, pid: int) -> int | None:
        fields = self._stat(pid)
        try:
            return int(fields[1]) if fields else None
        except (IndexError, ValueError):
            return None

    def children(self, pid: int) -> list[int]:
        out: list[int] = []
        for f in (self._proc / str(pid) / "task").glob("*/children"):
            try:
                out += [int(c) for c in f.read_text(encoding="utf-8").split()]
            except (OSError, ValueError):
                continue
        return out

    def command(self, pid: int) -> str:
        try:
            raw = (self._proc / str(pid) / "cmdline").read_bytes()
        except OSError:
            return ""
        return raw.replace(b"\0", b" ").decode(errors="replace").strip()


def notify(title: str, body: str) -> None:
    # "--" keeps a title or hint that starts with a dash from being read as an option. A missing or failing
    # notify-send must never take the list down: a lost notification is better than a dead UI.
    try:
        subprocess.run(["notify-send", "-a", "switcher", "--", title, body], check=False, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass


def key_advice(out: TextIO) -> None:
    posix.prefix_key_advice(out)
    print("ctrl+shift+arrow works too in a terminal that sends it as is, which most do.", file=out)


def host() -> Host:
    return Host(
        processes=ProcProcesses,
        shell=Sh(),
        notify=notify,
        attach=posix.attach,
        wake_bind=posix.wake_bind,
        wake_send=posix.wake_send,
        mux_socket=None,
        mux_env=None,
        tune_session=lambda tmux, session: None,  # the terminal sets the clipboard itself
        chord_groups=posix.ALL_CHORD_GROUPS,
        key_advice=key_advice,
        missing={},
    )
