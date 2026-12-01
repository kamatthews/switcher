"""The look decisions, not the pixels: nothing wraps, hints and folds read right, usage is coloured by level."""
import re

from helpers import NOW, make_paths, write_session
from rich.cells import cell_len
from rich.text import Text
from test_tui import IDLE, build, run, until

from switcher.ordering import Row
from switcher.prefs import Prefs
from switcher.sessions import Session
from switcher.tui.app import AgentList
from switcher.tui.look import DARK, LIGHT, agent_line, keys_line, title_line, usage_text
from switcher.usage import Usage, Window, usage_lines

AGENTS = [("web-platform-with-a-very-long-name", "%1", None, "shell", 60.0), ("b", "%2", "DEV", "shell", IDLE),
          ("c", "%3", "OPS", "shell", IDLE), ("d", "%4", "OPS", "shell", IDLE)]


def drawn(app) -> list[str]:
    return app.query_one(AgentList).render().plain.splitlines()


def shoot(app, steps, size=(48, 40)):
    return run(app, steps, size=size)


def test_at_30_columns_no_drawn_line_is_wider_than_30_cells(tmp_path):
    paths = make_paths(tmp_path)
    Prefs(collapsed={"ops"}).save(paths.prefs_file)
    app, _, _ = build(tmp_path, AGENTS, paths=paths,
                      screens={"%2": "│ Which serial port should I flash, ttyACM0 or ttyACM1? │\n"})

    async def steps(pilot):
        write_session(paths, 101, "b", "%2", status="waiting", age=30.0)
        await until(pilot, lambda: any("↳" in ln for ln in drawn(app)))
        return drawn(app)

    lines = shoot(app, steps, size=(30, 40))
    assert any("↳" in ln for ln in lines) and any("…" in ln for ln in lines) and any("▸ OPS" in ln for ln in lines)
    assert all(cell_len(ln) <= 30 for ln in lines), [ln for ln in lines if cell_len(ln) > 30]
    usage = Usage("someone-with-a-long-address@acmeapp.io · AcmeCo", Window(62, NOW + 4000), Window(84, NOW + 9 * 3600), NOW)
    for extra in (title_line(32, 2, None, 30, DARK), keys_line("/ filter  A add  X remove  G group  ? keys", 30, DARK),
                  *usage_text(usage, NOW, 30, DARK).split("\n")):
        assert cell_len(extra.plain) <= 30, extra.plain


def test_a_waiting_rows_hint_line_starts_with_the_arrow(tmp_path):
    app, _, paths = build(tmp_path, [("a", "%1", None, "shell", IDLE)], screens={"%1": "│ Allow Bash to run ls? │\n"})

    async def steps(pilot):
        write_session(paths, 100, "a", "%1", status="waiting", age=30.0)
        await until(pilot, lambda: any("↳" in ln for ln in drawn(app)))
        return drawn(app)

    lines = shoot(app, steps)
    at = next(n for n, ln in enumerate(lines) if "● a" in ln)
    assert lines[at + 1].strip().startswith("↳ Allow Bash to run ls?")


def test_a_collapsed_header_shows_the_closed_arrow_and_a_rule(tmp_path):
    app, _, _ = build(tmp_path, [("a", "%1", "DEV", "shell", IDLE), ("b", "%2", "OPS", "shell", IDLE)])

    async def steps(pilot):
        await pilot.press("space")  # the cursor starts on the DEV header
        await until(pilot, lambda: any("▸" in ln and "DEV" in ln for ln in drawn(app)))
        return drawn(app)

    lines = shoot(app, steps)
    dev = next(ln for ln in lines if "DEV" in ln)
    ops = next(ln for ln in lines if "OPS" in ln)
    assert dev.startswith("▸ DEV (1) ─") and dev.endswith("─")
    assert ops.startswith("▾ OPS (1) ─")


def _pct_style(text: Text, token: str) -> str:
    at = text.plain.index(token)
    return " ".join(str(s.style) for s in text.spans if s.start <= at < s.end)


def test_usage_percentages_are_green_then_amber_then_red():
    def line(pct: int) -> Text:
        return usage_text(Usage(None, Window(pct, NOW + 3600), None, NOW), NOW, 48, DARK)

    assert DARK.ok in _pct_style(line(17), "17%")
    assert DARK.warn in _pct_style(line(60), "60%")
    assert DARK.hot in _pct_style(line(85), "85%")
    assert "▰" in line(60).plain  # the bars show while the line has room


def _row(name: str, state: str, ctx: str = "41%") -> Row:
    session = Session(f"sid-{name}", name, 1, "/w", "%1", "shell", NOW, NOW, "claude-opus-5-5", 41.0)
    return Row(session, state, 120.0, "O-5.5", ctx, False)


def test_columns_line_up_and_never_overflow_from_30_to_80_cells():
    rows = [_row("a", "working"), _row("a-much-longer-name-than-fits", "waiting", "8%"), _row("mid-name", "idle", "100%")]
    for width in range(30, 81):
        lines = [agent_line(r, width, True, 5, "", DARK).plain for r in rows]
        assert all(cell_len(ln) <= width for ln in lines), (width, lines)
        ages = {ln.index("2m") for ln in lines}
        assert len(ages) == 1, (width, lines)


def test_a_light_theme_draws_with_the_light_palette(tmp_path):
    app, _, _ = build(tmp_path, [("a", "%1", None, "shell", IDLE)])

    async def steps(pilot):
        app.theme = "textual-light"
        await until(pilot, lambda: LIGHT.band in " ".join(str(s.style) for s in app.query_one(AgentList).render().spans))
        return app.query_one(AgentList).render(), drawn(app)

    text, lines = shoot(app, steps)
    styles = " ".join(str(s.style) for s in text.spans)
    assert LIGHT.band in styles and DARK.band not in styles
    assert any("● a" in ln for ln in lines)


def test_the_drawn_usage_lines_say_what_usage_lines_says():
    cases = [Usage("k@acme.org · Acme", Window(17, NOW + 4 * 3600 + 2400), Window(62, NOW + 2 * 86400), NOW),
             Usage(None, Window(99, NOW - 1), Window(49, NOW + 86400), NOW - 12 * 60),
             Usage("k@acme.org", None, None, None)]
    for u in cases:
        for width in (30, 48, 80):
            drawn_text = usage_text(u, NOW, width, DARK).plain
            assert re.sub(r"[▰▱]+ ", "", drawn_text) == "\n".join(usage_lines(u, NOW, width)), (width, drawn_text)
    assert "▰" in usage_text(cases[0], NOW, 48, DARK).plain  # both bars still fit a 48-column list


def test_a_narrow_key_line_drops_keys_one_at_a_time_and_keeps_demote_and_help_longest():
    footer = "/ filter  A add  X remove  G group  D demote  ? keys"
    assert keys_line(footer, 60, DARK).plain == footer
    assert keys_line(footer, 45, DARK).plain == "/ filter  A add  X remove  D demote  ? keys"
    assert keys_line(footer, 34, DARK).plain == "/ filter  A add  D demote  ? keys"
    assert keys_line(footer, 20, DARK).plain == "/ filter  ? keys"


def test_a_row_ready_for_review_has_its_own_dot_and_a_bright_name_and_a_done_one_is_dimmed():
    def dot_and_name(state):
        line = agent_line(_row("agent", state), 60, True, 5, "", DARK)
        dot = next(sp.style for sp in line.spans if sp.start <= 1 < sp.end)
        name = next((sp.style for sp in line.spans if sp.start <= 3 < sp.end), "")  # plain text has no span
        return str(dot), str(name)

    assert dot_and_name("review") == (DARK.review, "bold")
    assert dot_and_name("idle") == (DARK.idle, DARK.idle)
    assert len({dot_and_name(s)[0] for s in ("waiting", "review", "working", "idle")}) == 4


def test_the_title_counts_what_is_waiting_and_what_is_ready_for_review():
    assert title_line(12, 2, None, 60, DARK, review=3).plain.endswith("12 agents · 2 waiting · 3 to review")
    assert title_line(12, 0, None, 60, DARK, review=3).plain.endswith("12 agents · 3 to review")
    assert title_line(12, 2, None, 40, DARK, review=3).plain.endswith(" 2 waiting · 3 to review")  # the total goes first


def test_asleep_row_draws_moon():
    s = Session("sid-z", "z", 0, "/w/z", "%9", "asleep", NOW - 900, NOW - 900, None, None)
    line = agent_line(Row(s, "asleep", 900.0, "", "", False), 40, True, 6, "", DARK)
    assert line.plain.startswith(" ☾ z") and "●" not in line.plain
