"""One refresh of everything the list and the chords need: who is running, who is Active, and what the slot shows."""
import os
import time
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Mapping

from switcher import roster
from switcher.active import IDLE_TIMEOUT_S, ActiveBucket
from switcher.awake import AwakeFlags
from switcher.bridge import BridgeTail
from switcher.ordering import Snapshot, build_snapshot, last_activity, state_of
from switcher.review import ReviewMarks
from switcher.screen import looks_waiting
from switcher.sessions import Session, load_sessions
from switcher.sleep import SleepStore, blocking_children, sleep_candidates
from switcher.tmuxctl import PaneInfo, Tmux, occupant_in

_SCREEN_REFRESH_S = 2.0
SLEEP_AFTER_S = 3600.0
_SLEEP_CHECK_S = 60.0


@dataclass(frozen=True)
class Paths:
    sessions_dir: Path
    status_dir: Path
    bridge_log: Path
    active_file: Path
    roster_file: Path
    tmux_session: str
    prefs_file: Path
    wake_socket: Path
    committed_file: Path
    claude_json: Path
    review_file: Path
    sleep_dir: Path
    awake_file: Path
    bridge_sessions_dir: Path
    projects_dir: Path  # Claude Code's conversation files, one folder per project


def default_paths(env: Mapping[str, str] = os.environ) -> Paths:
    """Where Claude Code and bridge keep their files. SWITCHER_STATE_DIR and SWITCHER_ROSTER move them, for tests."""
    home = Path.home()
    roster_file = Path(env["SWITCHER_ROSTER"]) if env.get("SWITCHER_ROSTER") else roster.DEFAULT_PATH
    session = env.get("SESSION_NAME") or "switcher"
    if env.get("SWITCHER_STATE_DIR"):
        base = Path(env["SWITCHER_STATE_DIR"])
        return Paths(base / "sessions", base / "status", base / "log.jsonl", base / "active.json", roster_file, session,
                     base / "prefs.json", base / "wake.sock", base / "committed.json", base / "claude.json",
                     base / "review.json", base / "sleep", base / "awake.json", base / "bridge-sessions",
                     base / "projects")
    cache = home / ".cache" / "blur-agents"
    # A runtime dir is private to the user and cleaned on logout, which suits a socket; the cache dir is the fallback.
    runtime = env.get("XDG_RUNTIME_DIR")
    wake_socket = Path(runtime) / f"blur-switcher-{session}.sock" if runtime else cache / f"{session}.sock"
    return Paths(
        sessions_dir=home / ".claude" / "sessions",
        status_dir=home / ".cache" / "blur-agents" / "status",
        bridge_log=home / ".claude" / "bridge" / "log.jsonl",
        active_file=home / ".cache" / "blur-agents" / "active.json",
        roster_file=roster_file,
        tmux_session=session,
        prefs_file=cache / "prefs.json",
        wake_socket=wake_socket,
        committed_file=cache / f"committed-{session}.json",
        claude_json=home / ".claude.json",
        review_file=cache / "review.json",
        sleep_dir=cache / "sleep",
        awake_file=cache / "awake.json",
        bridge_sessions_dir=home / ".claude" / "bridge" / "sessions",
        projects_dir=home / ".claude" / "projects",
    )


class Poller:
    def __init__(self, paths: Paths, tmux: Tmux, pid_alive: Callable[[int], bool] | None = None,
                 clock: Callable[[], float] = time.time, persist: bool = True, sleeps: bool = False,
                 blocking: Callable[[int], bool] = blocking_children, env: Mapping[str, str] = os.environ) -> None:
        self.paths = paths
        self._clock = clock
        self._persist = persist  # only the list writes the bucket and review files; chords read them, so cannot race it
        self.bucket = ActiveBucket(paths.active_file)
        self.review = ReviewMarks(paths.review_file)
        self._tmux = tmux
        self._pid_alive = pid_alive
        self._bridge: BridgeTail | None = None
        self._bridge_last: dict[str, float] = {}
        self._first_seen: dict[str, float] = {}
        self._screens: dict[str, tuple[float, bool]] = {}
        self.sleep = SleepStore(paths.sleep_dir, paths.bridge_sessions_dir)
        self.awake = AwakeFlags(paths.awake_file)
        # Only the list puts agents to sleep: a chord's poller must never decide to end a Claude.
        self._sleeps = sleeps and persist
        self._blocking = blocking
        self._sleep_after = float(env.get("SWITCHER_SLEEP_AFTER_S") or SLEEP_AFTER_S)  # tests shorten it
        self._sleep_checked = float("-inf")
        self.pending_sleeps: list[Session] = []
        self.pending_wakes: set[str] = set()
        self._last_ask: dict[str, float] = {}  # newest ask (or wake notice) to each name
        self._had_pane: set[str] = set()
        self._idle_since: dict[str, float] = {}  # sleepers this poller has seen a stand-in pane for

    def refresh(self, now: float | None = None) -> Snapshot:
        now = self._clock() if now is None else now
        # Started on the first refresh so that its look-back window is measured from the same clock as everything else.
        bridge = self._bridge or BridgeTail(self.paths.bridge_log, since=now - IDLE_TIMEOUT_S)
        self._bridge = bridge
        events = bridge.poll()
        for ev in events:
            for name in (ev.sender, *ev.recipients):
                self._bridge_last[name] = max(self._bridge_last.get(name, 0.0), ev.ts)
            for name in ev.recipients:
                if ev.intent == "ASK" or ev.wake:  # bridge addresses a wake notice to its one subscriber only
                    self._last_ask[name] = max(self._last_ask.get(name, 0.0), ev.ts)

        panes = self._tmux.panes(self.paths.tmux_session)
        in_switcher = {p.pane_id for p in panes}
        sessions = [s for s in load_sessions(self.paths.sessions_dir, self.paths.status_dir, self._pid_alive)
                    if s.pane_id in in_switcher and s.tmux_session in (None, self.paths.tmux_session)]
        have_file = {s.pane_id for s in sessions}
        asleep = self._sleepers(panes, have_file)
        have_file |= {s.pane_id for s in asleep}
        file_less = [self._from_pane(p, now) for p in panes if p.agent and p.pane_id not in have_file]
        # Only an ASK wakes a sleeper; an FYI or DONE waits until it is woken. A bridge wake notice is the one FYI that
        # does, and only for its one subscriber (an owner decision, 2026-11-11). Any ask newer than the moment it went idle
        # was never answered, which also catches one that landed while its Claude was being ended.
        self.pending_wakes = {s.name for s in asleep
                              if self._last_ask.get(s.name, float("-inf")) > self._idle_since.get(s.name, 0.0)}

        activity: dict[str, float] = {}
        alive_until: dict[str, float] = {}
        for s in sessions:
            ts = last_activity(s, self._bridge_last)
            working = s.status in ("busy", "waiting")
            activity[s.name] = max(activity.get(s.name, 0.0), ts)
            alive_until[s.name] = max(alive_until.get(s.name, 0.0), now if working else ts)
            # A busy session counts however long it has been busy; note_activity refuses it again after a manual demotion.
            if working or now - ts <= IDLE_TIMEOUT_S:
                self.bucket.note_activity(s.name, ts)
        self.bucket.expire(alive_until, now)
        occupant = occupant_in(panes)
        shown = next((s.session_id for s in sessions if s.pane_id == occupant), None)
        review = self.review.update({s.session_id: state_of(s) for s in sessions}, shown, now)
        if self._persist:
            self.bucket.save()
            self.review.save()
        self.pending_sleeps = []
        # Never less often than the threshold itself, so a test's zero threshold is checked on every refresh.
        if self._sleeps and now - self._sleep_checked >= min(_SLEEP_CHECK_S, self._sleep_after):
            self._sleep_checked = now
            agent_of = {p.pane_id: p.agent for p in panes if p.agent}
            # The record is keyed by the pane's roster name, which up and the stand-in look it up by.
            named = [replace(s, name=agent_of[s.pane_id]) for s in sessions if s.pane_id in agent_of]
            self.pending_sleeps = sleep_candidates(named, self.review, occupant, self.awake, now, self._sleep_after,
                                                   self._blocking)

        everyone = sessions + asleep + file_less
        return build_snapshot(everyone, self.bucket.names, activity, occupant, now, review=review)

    def _sleepers(self, panes: list[PaneInfo], live_panes: set[str | None]) -> list[Session]:
        """A row per sleep record, from the record itself, since its Claude has no session file while it sleeps."""
        pane_of = {p.agent: p.pane_id for p in panes if p.agent}
        out = []
        self._idle_since = {}
        for name in sorted(self.sleep.names()):
            rec = self.sleep.read(name)
            pane_id = pane_of.get(name)
            if rec is None:
                continue
            if pane_id is None:
                # Only once its pane has been seen and is now gone (closed by hand): up starts the list before it starts
                # the stand-ins, so a record whose pane has not appeared yet is still waiting for one.
                if self._persist and panes and name in self._had_pane:  # [] may be a tmux error, which proves nothing
                    self.sleep.forget(name)
                    self._had_pane.discard(name)
                continue
            self._had_pane.add(name)
            if pane_id in live_panes:
                continue  # woken already; the record is about to be forgotten
            self._idle_since[name] = rec.idle_since
            status = _read_json_dict(self.paths.status_dir / f"{rec.session_id}.json")
            model = status.get("model") if isinstance(status.get("model"), dict) else {}
            ctx = status.get("context_window") if isinstance(status.get("context_window"), dict) else {}
            pct = ctx.get("used_percentage")
            out.append(Session(rec.session_id, name, 0, rec.dir, pane_id, "asleep", rec.since, rec.since,
                               model.get("id") if isinstance(model.get("id"), str) else None,
                               float(pct) if isinstance(pct, (int, float)) and not isinstance(pct, bool) else None))
        return out

    def _from_pane(self, p: PaneInfo, now: float) -> Session:
        """A pane whose Claude has not written a session file yet (for example a folder-trust dialog)."""
        first = self._first_seen.setdefault(p.pane_id, now)
        stamped = self._screens.get(p.pane_id)
        if stamped is None or now - stamped[0] >= _SCREEN_REFRESH_S:
            stamped = (now, looks_waiting(self._tmux.capture(p.pane_id)))
            self._screens[p.pane_id] = stamped
        return Session(f"pane:{p.pane_id}", p.agent, 0, "", p.pane_id, "waiting" if stamped[1] else "shell",
                       first, first, None, None)


def _read_json_dict(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
