"""Turn sessions into the two lists on screen: the Active bucket and the Roster."""
from dataclasses import dataclass
from typing import AbstractSet, Mapping, Sequence

from switcher.labels import ctx_label, model_label
from switcher.sessions import Session


@dataclass(frozen=True)
class Row:
    session: Session
    state: str  # "waiting" | "review" | "working" | "idle" | "asleep"
    since: float  # seconds in this state; for review and idle, seconds since it last did anything
    model: str
    ctx: str
    in_slot: bool


@dataclass(frozen=True)
class Snapshot:
    active: list[Row]
    roster: list[Row]
    slot_name: str | None


def last_activity(s: Session, bridge_last: Mapping[str, float]) -> float:
    # updatedAt only ever moves together with statusUpdatedAt, so the status change time is the activity time.
    return max(s.status_since, bridge_last.get(s.name, 0.0))


def state_of(s: Session, screen_waiting: bool = False) -> str:
    if s.status == "asleep":
        return "asleep"  # only the poller makes these, from a sleep record; no Claude is running
    if s.status == "waiting":
        return "waiting"
    if s.status == "busy":
        return "working"  # a screen that mentions a prompt while it works is only old text
    return "waiting" if screen_waiting else "idle"


# Needs input, ready for review, working, done: what wants you comes first, as in the Claude mobile app.
_RANK = {"waiting": 0, "review": 1, "working": 2, "idle": 3, "asleep": 3}
_RESTING = ("review", "idle", "asleep")


def build_snapshot(
    sessions: Sequence[Session],
    bucket: Sequence[str],
    activity: Mapping[str, float],
    slot_pane_id: str | None,
    now: float,
    screen_waiting: AbstractSet[str] = frozenset(),
    review: AbstractSet[str] = frozenset(),
) -> Snapshot:
    def act(s: Session) -> float:
        return activity.get(s.name, s.status_since)

    def row(s: Session) -> Row:
        state = state_of(s, s.name in screen_waiting)
        if state == "idle" and s.session_id in review:
            state = "review"  # session ids, not names: two sessions can share a title
        since = now - (act(s) if state in _RESTING else s.status_since)
        return Row(s, state, since, model_label(s.model_id), ctx_label(s.ctx_pct), slot_pane_id is not None and s.pane_id == slot_pane_id)

    # Two sessions can share a title; the one that did something most recently is the one the bucket means.
    chosen: dict[str, Session] = {}
    for s in sessions:
        if s.name not in chosen or act(s) > act(chosen[s.name]):
            chosen[s.name] = s
    # By state, then newest activity on top; the ctrl+super arrows walk this same order.
    active = sorted((row(chosen[n]) for n in set(bucket) if n in chosen),
                    key=lambda r: (_RANK[r.state], -act(r.session), r.session.name))
    in_active = {r.session.session_id for r in active}

    def key(r: Row) -> tuple:
        # Waiting and working: longest in the state first. Review and idle: most recently active first.
        within = r.since if r.state in _RESTING else -r.since
        return (_RANK[r.state], within, r.session.name)

    roster = sorted((row(s) for s in sessions if s.session_id not in in_active), key=key)
    slot_name = next((s.name for s in sessions if slot_pane_id is not None and s.pane_id == slot_pane_id), None)
    return Snapshot(active, roster, slot_name)
