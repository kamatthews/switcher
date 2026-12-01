from switcher.ordering import build_snapshot, last_activity, state_of
from switcher.sessions import Session

NOW = 10_000.0


def sess(name, status="shell", since=100.0, pane=None, model: str | None = "claude-sonnet-5-5", ctx: float | None = 32.0, sid=None) -> Session:
    return Session(
        session_id=sid or f"sid-{name}", name=name, pid=1, cwd="/w", pane_id=pane or f"%{abs(hash(name)) % 900}",
        status=status, status_since=since, updated_at=since, model_id=model, ctx_pct=ctx,
    )


def names(rows):
    return [r.session.name for r in rows]


def test_last_activity_is_the_later_of_the_status_change_and_a_bridge_message():
    s = sess("a", since=500.0)
    assert last_activity(s, {}) == 500.0
    assert last_activity(s, {"a": 700.0}) == 700.0
    assert last_activity(s, {"a": 300.0}) == 500.0


def test_roster_order_is_waiting_then_working_then_idle_by_recent_activity():
    sessions = [
        sess("w-new", "waiting", since=100.0), sess("w-old", "waiting", since=50.0),
        sess("b-new", "busy", since=80.0), sess("b-old", "busy", since=20.0),
        sess("i-old", "shell", since=900.0), sess("i-new", "shell", since=950.0),
    ]
    activity = {s.name: last_activity(s, {}) for s in sessions}
    snap = build_snapshot(sessions, [], activity, None, NOW)
    assert names(snap.roster) == ["w-old", "w-new", "b-old", "b-new", "i-new", "i-old"]
    assert [r.state for r in snap.roster] == ["waiting"] * 2 + ["working"] * 2 + ["idle"] * 2


def test_active_is_most_recent_activity_first_and_is_left_out_of_the_roster():
    sessions = [sess("a", since=300.0), sess("b"), sess("c", since=200.0), sess("d", "busy", since=400.0)]
    activity = {"a": 300.0, "c": 200.0, "d": 400.0}
    snap = build_snapshot(sessions, ["c", "a", "d"], activity, None, NOW)
    assert names(snap.active) == ["d", "a", "c"]
    assert names(snap.roster) == ["b"]


def test_active_puts_needs_input_then_review_then_working_then_done_each_newest_first():
    sessions = [
        sess("done-old", since=100.0), sess("done-new", since=600.0),
        sess("work-old", "busy", since=200.0), sess("work-new", "busy", since=700.0),
        sess("review-old", since=300.0), sess("review-new", since=800.0),
        sess("ask-old", "waiting", since=400.0), sess("ask-new", "waiting", since=900.0),
    ]
    activity = {s.name: s.status_since for s in sessions}
    snap = build_snapshot(sessions, [s.name for s in sessions], activity, None, NOW,
                          review={"sid-review-old", "sid-review-new"})
    assert names(snap.active) == ["ask-new", "ask-old", "review-new", "review-old", "work-new", "work-old",
                                  "done-new", "done-old"]
    assert [r.state for r in snap.active] == ["waiting"] * 2 + ["review"] * 2 + ["working"] * 2 + ["idle"] * 2


def test_the_roster_puts_review_after_waiting_and_before_working():
    sessions = [sess("i", since=950.0), sess("b", "busy", since=80.0), sess("r", since=900.0), sess("w", "waiting")]
    snap = build_snapshot(sessions, [], {s.name: s.status_since for s in sessions}, None, NOW, review={"sid-r"})
    assert names(snap.roster) == ["w", "r", "b", "i"]
    assert snap.roster[1].since == NOW - 900.0  # how long it has been ready, like idle


def test_only_an_idle_session_can_be_waiting_for_review():
    snap = build_snapshot([sess("b", "busy")], [], {}, None, NOW, review={"sid-b"})
    assert [r.state for r in snap.roster] == ["working"]


def test_active_ties_on_activity_break_by_name():
    sessions = [sess("b"), sess("a")]
    snap = build_snapshot(sessions, ["b", "a"], {"a": 100.0, "b": 100.0}, None, NOW)
    assert names(snap.active) == ["a", "b"]


def test_a_bucket_name_with_no_running_session_is_skipped():
    snap = build_snapshot([sess("a")], ["ghost", "a"], {}, None, NOW)
    assert names(snap.active) == ["a"]


def test_two_sessions_with_one_name_show_the_most_recent_in_active_and_the_other_in_roster():
    old, new = sess("same", since=100.0, sid="old"), sess("same", since=900.0, sid="new")
    snap = build_snapshot([old, new], ["same"], {}, None, NOW)
    assert [r.session.session_id for r in snap.active] == ["new"]
    assert [r.session.session_id for r in snap.roster] == ["old"]


def test_since_is_the_state_clock_for_working_and_waiting_and_idle_time_for_idle():
    sessions = [sess("busy", "busy", since=9000.0), sess("wait", "waiting", since=9500.0), sess("idle", "shell", since=1000.0)]
    snap = build_snapshot(sessions, [], {"idle": 8000.0}, None, NOW)
    by = {r.session.name: r.since for r in snap.roster}
    assert by == {"busy": 1000.0, "wait": 500.0, "idle": 2000.0}


def test_a_screen_that_looks_waiting_turns_idle_into_waiting_but_never_busy():
    assert state_of(sess("a", "shell"), screen_waiting=True) == "waiting"
    assert state_of(sess("a", "busy"), screen_waiting=True) == "working"
    assert state_of(sess("a", "shell")) == "idle"
    assert state_of(sess("a", "waiting")) == "waiting"


def test_the_row_whose_pane_is_in_the_slot_is_marked():
    a, b = sess("a", pane="%1"), sess("b", pane="%2")
    snap = build_snapshot([a, b], ["a"], {}, "%2", NOW)
    assert snap.slot_name == "b"
    assert [r.in_slot for r in snap.active] == [False]
    assert [r.in_slot for r in snap.roster] == [True]


def test_rows_carry_ready_made_model_and_context_text_with_placeholders_when_unknown():
    snap = build_snapshot([sess("a", model="claude-opus-5-5", ctx=71.9), sess("b", model=None, ctx=None)], ["a", "b"], {}, None, NOW)
    assert [(r.model, r.ctx) for r in snap.active] == [("O-5.5", "71%"), ("?", "--")]


def test_asleep_sorts_with_idle():
    assert state_of(sess("z", status="asleep")) == "asleep"
    sessions = [sess("i-new", since=950.0), sess("z", "asleep", since=900.0), sess("w", "waiting"),
                sess("i-old", since=800.0)]
    snap = build_snapshot(sessions, [], {}, None, NOW)
    assert names(snap.roster) == ["w", "i-new", "z", "i-old"]
    assert [r.state for r in snap.roster][2] == "asleep"
