"""Builders for the files Claude Code writes, shared by the poller and chord tests."""
import dataclasses
import json
from pathlib import Path

from switcher.state import Paths
from switcher.tmuxctl import PaneInfo

NOW = 1_800_000_000.0


def make_paths(tmp_path: Path, tmux_session: str = "sw") -> Paths:
    for d in ("sessions", "status"):
        (tmp_path / d).mkdir(exist_ok=True)
    return Paths(
        sessions_dir=tmp_path / "sessions", status_dir=tmp_path / "status", bridge_log=tmp_path / "log.jsonl",
        active_file=tmp_path / "active.json", roster_file=tmp_path / "roster.json", tmux_session=tmux_session,
        prefs_file=tmp_path / "prefs.json", wake_socket=tmp_path / "wake.sock", committed_file=tmp_path / "committed.json",
        claude_json=tmp_path / "claude.json", review_file=tmp_path / "review.json",
        sleep_dir=tmp_path / "sleep", awake_file=tmp_path / "awake.json", bridge_sessions_dir=tmp_path / "bridge-sessions",
        projects_dir=tmp_path / "projects",
    )


def write_session(paths: Paths, pid: int, name: str, pane: str, status: str = "shell", age: float = 7200.0,
                  model: str | None = "claude-sonnet-5-5", pct: float = 32.0, tmux_session: str = "sw") -> str:
    sid = f"sid-{name}"
    ms = int((NOW - age) * 1000)
    (paths.sessions_dir / f"{pid}.json").write_text(json.dumps({
        "pid": pid, "sessionId": sid, "name": name, "cwd": f"/w/{name}", "tmux": f"{tmux_session}:@1.{pane}",
        "status": status, "statusUpdatedAt": ms, "updatedAt": ms,
    }))
    if model is not None:
        (paths.status_dir / f"{sid}.json").write_text(json.dumps({
            "model": {"id": model}, "context_window": {"used_percentage": pct},
        }))
    return sid


def bridge_line(ts_epoch: float, frm: str, *to: str) -> str:
    from datetime import datetime, timezone
    iso = datetime.fromtimestamp(ts_epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return json.dumps({"id": "x", "ts": iso, "from": f"alice/{frm}", "to": [f"alice/{t}" for t in to]}) + "\n"


class FakeTmux:
    def __init__(self, panes: list[PaneInfo], occupant: str | None = None, screens: dict[str, str] | None = None) -> None:
        self._panes, self._occupant, self._screens = panes, occupant, screens or {}
        self.swaps: list[str] = []
        self.focused: list[str] = []
        self.messages: list[str] = []
        self.gone: set[str] = set()  # panes still listed but already dead, so a swap into the slot fails
        self.fits: list[str] = []
        self.list_focused = True  # what has_focus answers for every pane: is the user in the list
        self.commands: list[list[str]] = []

    def panes(self, session: str) -> list[PaneInfo]:
        # As in tmux, the slot's occupant is whichever non-list pane sits in window "ui"; a swap moves the old one out.
        def placed(p: PaneInfo) -> PaneInfo:
            if p.role == "list":
                return p
            if p.pane_id == self._occupant:
                return dataclasses.replace(p, window_name="ui")
            return dataclasses.replace(p, window_name=f"w{p.pane_id}") if p.window_name == "ui" else p
        return [placed(p) for p in self._panes]

    def slot_occupant(self, session: str) -> str | None:
        return self._occupant

    def capture(self, pane_id: str) -> str:
        return self._screens.get(pane_id, "")

    def swap_into_slot(self, session: str, pane_id: str) -> bool:
        if pane_id not in {p.pane_id for p in self._panes} or pane_id == self._occupant or pane_id in self.gone:
            return False
        self.swaps.append(pane_id)
        self._occupant = pane_id
        return True

    def focus(self, pane_id: str) -> None:
        self.focused.append(pane_id)

    def has_focus(self, pane_id: str) -> bool:
        return self.list_focused

    def fit_windows(self, session: str) -> None:
        self.fits.append(session)

    def message(self, text: str) -> None:
        self.messages.append(text)

    def command(self, *args: str) -> str:
        """Only the split-window that puts a placeholder in an empty slot, and the option that marks it; anything else
        is a test that needs more."""
        if args[:2] == ("set-option", "-p") and args[4:] == ("@role", "placeholder"):
            self._panes = [PaneInfo(p.pane_id, p.window_id, p.window_name, p.agent, "placeholder") if p.pane_id == args[3]
                           else p for p in self._panes]
            return ""
        assert args[0] == "split-window", args
        self.commands.append(list(args))
        new = f"%{900 + len(self.commands)}"
        self._panes = [*self._panes, PaneInfo(new, "@1", "ui", "", "")]
        self._occupant = new
        return new + "\n"


def pane(pane_id: str, agent: str = "", window: str = "w", role: str = "") -> PaneInfo:
    return PaneInfo(pane_id, "@1", window, agent, role)
