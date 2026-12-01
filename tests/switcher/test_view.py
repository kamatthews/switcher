from helpers import NOW

from switcher.ordering import build_snapshot
from switcher.sessions import Session
from switcher.view import (EMPTY_TEXT, ViewRow, after_leaving_active, build_view, cursor_index, next_agent, row_key,
                           row_text, selectable, step, window_start)


def sess(name, status="shell", since=NOW - 7200, pane=None, model="claude-sonnet-5-5", ctx=32.0, cwd="/w") -> Session:
    return Session(f"sid-{name}", name, 1, cwd, pane, status, since, since, model, ctx)


def snap_of(sessions, bucket=()):
    return build_snapshot(sessions, list(bucket), {}, None, NOW)


def headers(view):
    return [v.text for v in view if v.kind == "header"]


def names(view):
    return [v.row.session.name for v in view if v.kind == "agent"]


def test_an_empty_list_shows_the_empty_state():
    assert build_view(snap_of([]), {}, set()) == [ViewRow("empty", EMPTY_TEXT)]


def test_active_first_then_groups_in_roster_order_then_other():
    sessions = [sess(n) for n in ("a", "b", "c", "d", "e")]
    groups = {"a": "DEV", "b": "DEV", "c": "OPS", "d": "DEV", "e": None}
    view = build_view(snap_of(sessions, ["a"]), groups, set())
    assert headers(view) == ["ACTIVE (1)", "DEV (2)", "OPS (1)", "OTHER (1)"]
    assert names(view) == ["a", "b", "d", "c", "e"]


def test_agents_missing_from_groups_go_under_other():
    view = build_view(snap_of([sess("a"), sess("b")]), {"a": "DEV"}, set())
    assert headers(view) == ["ACTIVE (0)", "DEV (1)", "OTHER (1)"]


def test_a_group_whose_agents_are_all_active_has_no_header():
    view = build_view(snap_of([sess("a"), sess("b")], ["a"]), {"a": "DEV", "b": "OPS"}, set())
    assert headers(view) == ["ACTIVE (1)", "OPS (1)"]


def test_rows_inside_a_group_keep_the_roster_order():
    sessions = [sess("idle", since=NOW - 9000), sess("wait", "waiting", since=NOW - 60), sess("work", "busy", since=NOW - 60)]
    view = build_view(snap_of(sessions), {s.name: "G" for s in sessions}, set())
    assert names(view) == ["wait", "work", "idle"]


def test_group_headers_carry_the_group_key_and_the_active_header_has_none():
    view = build_view(snap_of([sess("a"), sess("b")], ["a"]), {"a": "Dev", "b": "Dev"}, set())
    active, group = [v for v in view if v.kind == "header"]
    assert active.group is None and group.group == "dev"


def test_a_collapsed_group_shows_its_header_and_count_but_no_rows():
    sessions = [sess("a"), sess("b"), sess("c")]
    groups = {"a": "DEV", "b": "DEV", "c": "OPS"}
    view = build_view(snap_of(sessions), groups, {"dev"})
    dev = next(v for v in view if v.text == "DEV (2)")
    assert dev.collapsed and dev.group == "dev"
    assert names(view) == ["c"]
    assert not next(v for v in view if v.text == "OPS (1)").collapsed


def test_collapsing_every_group_is_not_reported_as_an_empty_filter():
    view = build_view(snap_of([sess("a")]), {"a": "G"}, {"g"})
    assert headers(view) == ["ACTIVE (0)", "G (1)"]


def test_group_spelling_is_case_insensitive():
    view = build_view(snap_of([sess("a"), sess("b")]), {"a": "dev", "b": "DEV"}, set())
    assert headers(view) == ["ACTIVE (0)", "DEV (2)"]
    assert [v.group for v in view if v.kind == "header" and v.group] == ["dev"]


def test_a_waiting_row_with_a_hint_gets_a_hint_row_after_it():
    sessions = [sess("a", "waiting"), sess("b", "waiting")]
    view = build_view(snap_of(sessions), {"a": "G", "b": "G"}, set(), hints={"a": "Allow Bash?"})
    kinds = [(v.kind, v.text) for v in view if v.kind in ("agent", "hint")]
    assert [k for k, _ in kinds] == ["agent", "hint", "agent"]
    hint = next(v for v in view if v.kind == "hint")
    assert hint.text == "Allow Bash?" and hint.row.session.name == "a"


def test_a_hint_for_an_agent_that_is_not_waiting_is_ignored():
    view = build_view(snap_of([sess("a", "busy")]), {"a": "G"}, set(), hints={"a": "Allow Bash?"})
    assert not [v for v in view if v.kind == "hint"]


def test_a_collapsed_group_shows_no_hints_either():
    view = build_view(snap_of([sess("a", "waiting")]), {"a": "G"}, {"g"}, hints={"a": "Allow Bash?"})
    assert not [v for v in view if v.kind == "hint"]


def test_filter_matches_name_group_or_folder_case_insensitively_and_ignores_collapse():
    sessions = [sess("alpha", cwd="/x/one"), sess("beta", cwd="/x/Needle"), sess("gamma", cwd="/x/two"), sess("delta")]
    groups = {"alpha": "DEV", "beta": "OPS", "gamma": "Zephyr", "delta": "Acme"}
    collapsed = {"dev", "ops", "zephyr", "acme"}
    assert names(build_view(snap_of(sessions), groups, collapsed, "ALPH")) == ["alpha"]
    assert names(build_view(snap_of(sessions), groups, collapsed, "needle")) == ["beta"]
    assert names(build_view(snap_of(sessions), groups, collapsed, "zeph")) == ["gamma"]
    view = build_view(snap_of(sessions), groups, collapsed, "a")
    assert names(view) == ["alpha", "beta", "gamma", "delta"]
    assert not any(v.collapsed for v in view if v.kind == "header")


def test_filter_counts_only_the_matches():
    sessions = [sess("dev-a"), sess("dev-b"), sess("other")]
    view = build_view(snap_of(sessions), {s.name: "G" for s in sessions}, set(), "dev")
    assert headers(view) == ["G (2)"]


def test_filter_is_a_plain_substring_not_a_regex():
    view = build_view(snap_of([sess("a.b"), sess("axb")]), {}, set(), ".")
    assert names(view) == ["a.b"]


def test_a_filter_that_matches_nothing_says_so():
    view = build_view(snap_of([sess("a")]), {"a": "G"}, set(), "(")
    assert view == [ViewRow("empty", "No agents match “(”.")]


def test_while_filtering_an_empty_active_section_is_hidden():
    sessions = [sess("a"), sess("b")]
    groups = {"a": "G", "b": "G"}
    assert headers(build_view(snap_of(sessions), groups, set())) == ["ACTIVE (0)", "G (2)"]
    assert headers(build_view(snap_of(sessions), groups, set(), "a")) == ["G (1)"]


def test_filter_also_narrows_the_active_section():
    sessions = [sess("a"), sess("b"), sess("c")]
    view = build_view(snap_of(sessions, ["a", "b"]), {}, set(), "b")
    assert headers(view) == ["ACTIVE (1)"]
    assert names(view) == ["b"]


def test_selectable_lists_agent_rows_in_screen_order():
    sessions = [sess("a", "waiting"), sess("b"), sess("c")]
    view = build_view(snap_of(sessions, ["c"]), {"a": "G", "b": "G", "c": "G"}, set(), hints={"a": "?"})
    assert [r.session.name for r in selectable(view)] == ["c", "a", "b"]
    assert selectable([ViewRow("empty", EMPTY_TEXT)]) == []


def agent_row(name="web-platform", **kw):
    return snap_of([sess(name, "busy", since=NOW - 120, **kw)]).roster[0]


def test_row_text_matches_the_v1_row_format():
    text = row_text(agent_row(), 80, show_meta=True)
    assert text.split() == ["●", "web-platform", "2m", "S-5.5", "32%"]
    assert len(text) == 80


def test_row_text_without_meta_has_no_model_or_context_and_fits_the_width():
    for width in (30, 80):
        text = row_text(agent_row(), width, show_meta=False)
        assert text.split() == ["●", "web-platform", "2m"]
        assert len(text) == width
    assert "…" in row_text(agent_row("x" * 100), 40, show_meta=False)
    assert len(row_text(agent_row("x" * 100), 40, show_meta=False)) == 40


def test_row_text_marks_the_slot_and_never_exceeds_a_tiny_width():
    snap = build_snapshot([sess("a", pane="%1")], [], {}, "%1", NOW)
    row = snap.roster[0]
    assert row_text(row, 80, True).startswith("▶")
    for show_meta in (True, False):
        for width in (0, 5, 12):
            assert len(row_text(row, width, show_meta)) <= width


def test_the_cursor_follows_its_session_when_the_list_reorders():
    trio = [sess("a"), sess("b"), sess("c")]
    groups = {n: "G" for n in "abc"}
    before = build_view(build_snapshot(trio, [], {}, None, NOW), groups, set())
    trio[1] = sess("b", "waiting", since=NOW - 60)  # b starts waiting, so it jumps to the top of its group
    after = build_view(build_snapshot(trio, [], {}, None, NOW), groups, set())
    at_before = cursor_index(before, "sid-b", fallback=0)
    at_after = cursor_index(after, "sid-b", fallback=at_before)
    assert before[at_before].row.session.name == "b" and after[at_after].row.session.name == "b"
    assert at_after < at_before


def test_a_vanished_session_falls_back_to_the_nearest_row():
    view = build_view(snap_of([sess("a"), sess("b")]), {"a": "G", "b": "G"}, set())
    assert view[cursor_index(view, "gone", fallback=99)].row.session.name == "b"
    assert cursor_index(view, "gone", fallback=0) == 1  # the ACTIVE header is never where the cursor lands
    assert cursor_index([ViewRow("empty", EMPTY_TEXT)], "gone", fallback=0) == -1


def test_step_moves_over_agents_and_group_headers_and_clamps():
    sessions = [sess("a", "waiting"), sess("b")]
    view = build_view(snap_of(sessions, ["a"]), {"a": "G", "b": "G"}, set(), hints={"a": "Allow Bash?"})
    # ACTIVE header, a, a's hint, G header, b: the hint and the ACTIVE header are skipped.
    assert step(view, "sid-a", +1) == "group:g"
    assert step(view, "group:g", +1) == "sid-b"
    assert step(view, "sid-b", +1) == "sid-b"
    assert step(view, "sid-a", -1) == "sid-a"
    assert step(view, None, +1) == "sid-a"
    assert step([ViewRow("empty", EMPTY_TEXT)], None, +1) is None


def test_row_keys_name_agents_by_session_and_groups_by_key():
    view = build_view(snap_of([sess("a"), sess("b")], ["a"]), {"a": "Dev", "b": "Dev"}, set())
    assert [row_key(v) for v in view] == [None, "sid-a", "group:dev", "sid-b"]


def test_the_cursor_line_stays_visible_when_the_list_is_taller_than_the_pane():
    assert window_start(total=5, height=10, at=4) == 0
    for at in (0, 15, 29):
        start = window_start(total=30, height=10, at=at)
        assert 0 <= start <= 20 and start <= at < start + 10
    assert window_start(total=30, height=0, at=5) == 0


def test_a_wheel_scrolled_window_starts_where_it_was_scrolled_and_stops_at_either_end():
    assert window_start(total=30, height=10, at=0, top=7) == 7
    assert window_start(total=30, height=10, at=0, top=-4) == 0
    assert window_start(total=30, height=10, at=0, top=99) == 20
    assert window_start(total=5, height=10, at=0, top=3) == 0


def test_after_leaving_active_the_cursor_takes_the_next_active_agent_then_the_one_before():
    sessions = [sess(n) for n in ("a", "b", "c", "d")]
    view = build_view(snap_of(sessions, ["a", "b", "c"]), {"d": "g"}, set())
    assert after_leaving_active(view, "sid-a") == "sid-b"
    assert after_leaving_active(view, "sid-c") == "sid-b"  # the last Active agent: the one above, still in Active


def test_after_the_only_active_agent_leaves_the_cursor_takes_what_followed_it():
    view = build_view(snap_of([sess("a"), sess("d")], ["a"]), {"d": "g"}, set())
    assert after_leaving_active(view, "sid-a") == "group:g"
    assert after_leaving_active(view, "sid-d") is None  # not in Active: the cursor stays where it is


def test_next_agent_skips_headers_and_wraps_at_both_ends():
    view = build_view(snap_of([sess(n) for n in "abd"], ["a", "b"]), {"d": "g"}, set())
    assert next_agent(view, "sid-a", +1) == "sid-b"
    assert next_agent(view, "sid-b", +1) == "sid-d"  # over the group header
    assert next_agent(view, "sid-d", +1) == "sid-a"  # wraps to the top
    assert next_agent(view, "sid-a", -1) == "sid-d"
    assert next_agent(view, "group:g", +1) == "sid-d"  # from a header, the agent under it
    assert next_agent(view, None, +1) == "sid-a"


def test_next_agent_with_no_agents_on_screen_is_none():
    view = build_view(snap_of([sess("d")], []), {"d": "g"}, {"g"})  # its only group is folded
    assert next_agent(view, "group:g", +1) is None
