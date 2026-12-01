"""Read the files Claude Code writes about each running session."""
import json
import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from switcher import host


@dataclass(frozen=True)
class Session:
    session_id: str
    name: str
    pid: int
    cwd: str
    pane_id: str | None
    status: str  # "shell" (idle at the prompt), "busy" or "waiting"; any other value passes through
    status_since: float  # epoch seconds
    updated_at: float  # epoch seconds
    model_id: str | None
    ctx_pct: float | None
    tmux_session: str | None = None  # the session the pane was started in, from the same field as pane_id
    name_source: str | None = None  # "user" when the name is a /rename title; "derived" when Claude made it up
    background: bool = False  # run by Claude Code's background service ("kind": "bg"), not in a terminal


_PANE = re.compile(r"\.(%\d+)$")


def session_from_target(target: str | None) -> str | None:
    # Pane ids are only unique within one tmux server, so the session name is what tells a foreign pane apart.
    if not target or ":" not in target:
        return None
    return target.split(":", 1)[0] or None


def pane_id_from_target(target: str | None) -> str | None:
    # Only the pane id is used: the window id in this field goes stale once a pane is swapped elsewhere.
    m = _PANE.search(target or "")
    return m.group(1) if m else None


def _alive_now(pid: int) -> bool:
    # A snapshot never sees a later exit, so each poll of a process that is being ended takes a fresh one.
    return host.current().processes().alive(pid)


def end_session(pid: int, wait_s: float = 10.0, alive: Callable[[int], bool] = _alive_now) -> bool:
    """Ask a Claude to exit and wait for it. SIGTERM is a clean exit: the conversation is saved and can be resumed.

    Windows has no SIGTERM: os.kill ends the process outright. Claude writes each message to its conversation file as
    it goes, so an agent ended between turns resumes whole; the A key asks before ending one that is not idle.
    """
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    except OSError:  # Windows: no such process (it reports an invalid parameter rather than a lookup error)
        return not alive(pid)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.1)
    return not alive(pid)


def end_background_session(session_id: str, pid: int, wait_s: float = 10.0,
                           run: Callable[[list[str]], object] | None = None,
                           alive: Callable[[int], bool] = _alive_now) -> bool:
    """Stop a background Claude through Claude Code and wait for it. A signal is no good here: the background service
    sees its session die and relaunches it, so the same conversation would end up running twice. The conversation is kept."""
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30))
    try:
        # A background job goes by the first 8 characters of its session id (claude agents --json lists it as "id").
        r = run(["claude", "stop", session_id[:8]])
    except (OSError, subprocess.SubprocessError):
        return False
    if getattr(r, "returncode", 1) != 0:
        return False
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.1)
    return not alive(pid)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# These files belong to Claude Code, which may change a field's type or write null while starting up.
# Anything unexpected becomes "unknown" here, so nothing downstream ever sees a surprising type.
def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _seconds(epoch_ms: object) -> float:
    n = _number(epoch_ms)
    return n / 1000 if n is not None else 0.0


def _section(d: dict, key: str) -> dict:
    value = d.get(key)
    return value if isinstance(value, dict) else {}


def load_sessions(
    sessions_dir: Path, status_dir: Path, pid_alive: Callable[[int], bool] | None = None
) -> list[Session]:
    # One snapshot answers for every session, so a system that must run a program to list processes runs it once.
    pid_alive = pid_alive or host.current().processes().alive
    out: list[Session] = []
    for path in sorted(Path(sessions_dir).glob("*.json")):
        rec = _read_json(path)
        if rec is None or not isinstance(rec.get("pid"), int) or not isinstance(rec.get("sessionId"), str):
            continue
        if not pid_alive(rec["pid"]):
            continue
        sid = rec["sessionId"]
        status = _read_json(Path(status_dir) / f"{sid}.json") or {}
        model, ctx = _section(status, "model"), _section(status, "context_window")
        cwd = _text(rec.get("cwd")) or ""
        out.append(Session(
            session_id=sid,
            name=_text(rec.get("name")) or Path(cwd).name or sid[:8],
            pid=rec["pid"],
            cwd=cwd,
            pane_id=pane_id_from_target(rec.get("tmux")),
            status=_text(rec.get("status")) or "shell",
            status_since=_seconds(rec.get("statusUpdatedAt")),
            updated_at=_seconds(rec.get("updatedAt")),
            model_id=_text(model.get("id")),
            ctx_pct=_number(ctx.get("used_percentage")),
            tmux_session=session_from_target(_text(rec.get("tmux"))),
            name_source=_text(rec.get("nameSource")),
            background=rec.get("kind") == "bg",
        ))
    return out


def has_conversation(projects_dir: Path, session_id: str) -> bool:
    """A conversation file exists for this session. A fresh session has none until its first message."""
    return any(Path(projects_dir).glob(f"*/{session_id}.jsonl"))


def conversation_title(projects_dir: Path, session_id: str) -> str | None:
    """The last /rename title written into a conversation's file, or None if it was never renamed."""
    for path in Path(projects_dir).glob(f"*/{session_id}.jsonl"):
        title = None
        try:
            with path.open(encoding="utf-8", errors="replace") as f:
                for line in f:
                    if '"custom-title"' not in line:  # cheap filter: these files run to tens of megabytes
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(rec, dict) and rec.get("type") == "custom-title" and isinstance(rec.get("customTitle"), str):
                        title = rec["customTitle"]
        except OSError:
            continue
        if title:
            return title
    return None


def with_titles(sessions: list[Session], projects_dir: Path) -> list[Session]:
    """Swap a made-up name for the /rename title. A session that was resumed without -n keeps its title only in
    the conversation file, and its session file shows a name derived from the folder instead."""
    out = []
    for s in sessions:
        title = conversation_title(projects_dir, s.session_id) if s.name_source != "user" else None
        out.append(replace(s, name=title) if title else s)
    return out
