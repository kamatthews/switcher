import re
import time

import pytest

import switcher.transcript as transcript
from switcher.history import Block
from switcher.transcript import BOLD, CODE, cells, clip, inline, lay_out, markdown, pinned, wrap

_SGR = re.compile(r"\x1b\[[0-9;]*m")
MON = 1794338040.0  # Tuesday 10 Nov 2026, 19:14 UTC
DAY = 86400.0


@pytest.fixture(autouse=True)
def utc(monkeypatch):
    # The file's times are UTC and are shown in local time; pin it so the expected clock is the same everywhere.
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def plain(lines):
    return [_SGR.sub("", ln) for ln in lines]


def words(rows):
    return ["".join(t for t, _ in spans) for spans, _ in rows]


def test_cells_and_clip_count_wide_characters():
    assert cells("abc") == 3 and cells("界a") == 3 and cells("é") == 1
    assert clip("界界界", 5) == "界界" and clip("abc", 5) == "abc"


def test_wrap_breaks_at_spaces_and_reports_cells():
    rows = wrap([("the quick brown fox", 0)], 9)
    assert words(rows) == ["the quick", "brown fox"] and [used for _, used in rows] == [9, 9]
    assert words(wrap([("a b c d", 0)], 5, first=1)) == ["a", "b c d"]
    assert words(wrap([("", 0)], 5)) == [""]


def test_wrap_breaks_a_long_word_and_always_ends():
    assert words(wrap([("abcdefgh", 0)], 3)) == ["abc", "def", "gh"]
    assert words(wrap([("a 界界界 b", 0)], 4)) == ["a", "界界", "界 b"]
    # A two-cell character cannot fit one cell; it still gets a line of its own and the loop still ends.
    assert words(wrap([("界界", 0)], 1)) == ["界", "界"]
    assert words(wrap([("x", 0)], 0)) == ["x"]


def test_inline_marks():
    assert inline("plain") == [("plain", 0)]
    assert inline("a **b `c`** `d` e") == [("a ", 0), ("b ", BOLD), ("c", BOLD | CODE), (" ", 0), ("d", CODE), (" e", 0)]
    assert inline("2 ** 3 and a lone `tick") == [("2 ** 3 and a lone `tick", 0)]


def test_wrap_keeps_styles_across_a_break():
    rows = wrap(inline("say **hello there** now"), 10)
    assert rows[0][0] == [("say ", 0), ("hello", BOLD)] and rows[1][0] == [("there", BOLD), (" now", 0)]


def test_markdown_blocks():
    out = plain(markdown("# Title\n\ntext `code` here\n- one\n  - two words that wrap\n1. first\n> quoted\n---\n```\nx = 1\n```", 16))
    assert out == ["Title", "", "text code here", "- one", "  - two words", "    that wrap", "1. first", "▎ quoted",
                   "─" * 16, "  x = 1"]


def test_markdown_colours_code_and_bold_like_claude():
    line = markdown("run `pytest` **now**", 40)[0]
    assert "\x1b[38;5;153mpytest\x1b[0m" in line and "\x1b[1mnow\x1b[0m" in line


def test_table_is_drawn_as_a_grid():
    out = plain(markdown("| What | Result |\n|---|---|\n| MR | merged |\n| CI | ok |", 40))
    assert out == ["┌──────┬────────┐",
                   "│ What │ Result │",
                   "├──────┼────────┤",
                   "│ MR   │ merged │",
                   "├──────┼────────┤",
                   "│ CI   │ ok     │",
                   "└──────┴────────┘"]


def test_table_wraps_its_cells_to_fit_and_survives_no_room():
    src = "| Step | Result |\n|---|---|\n| MR !24 | merged as 086532c3 after its pipeline passed on the second run |"
    out = plain(markdown(src, 30))
    assert all(cells(ln) == 30 for ln in out) and out[0].startswith("┌") and "pipeline" in " ".join(out)
    assert "second" in " ".join(out)  # nothing is cut, only wrapped
    tiny = plain(markdown(src, 9))
    assert all(cells(ln) <= 9 for ln in tiny) and "│" in tiny[0]
    ragged = plain(markdown("| a | b |\n|---|---|\n| only one |\n| x | y | z |", 40))
    assert all(cells(ln) == cells(ragged[0]) for ln in ragged)


def test_prompt_is_a_band_across_the_pane_with_its_time():
    laid = lay_out([Block("you", "fix the flake\n\nplease", MON)], 30)
    day, gap, *band = plain(laid.lines)
    assert "Tuesday 10 Nov" in day and cells(day) == 30 and gap == ""
    assert band == ["❯ fix the flake        7:14 PM", " " * 30, "  please" + " " * 22]
    assert all(ln.startswith("\x1b[48;5;237m") for ln in laid.lines[2:])
    assert laid.anchors == [2] and laid.owner == [-1, -1, 0, 0, 0]


def test_a_long_prompt_is_folded_until_expanded():
    b = Block("you", "\n".join(f"log line {i}" for i in range(40)))
    folded = plain(lay_out([b], 40).lines)
    assert len(folded) == transcript.PROMPT_LINES and "29 more lines" in folded[-1]
    assert len(lay_out([b], 40, detail=True).lines) == 40


def test_days_runs_and_gaps():
    blocks = [
        Block("you", "one", MON), Block("claude", "ok", MON + 5),
        Block("bridge_in", "merge it", MON + 10, "coordinator", "ASK"),
        Block("event", "background: wait · completed", MON + 11),
        Block("bridge_out", "merged", MON + 12, "", "DONE"),
        Block("turn", "4m 49s", MON + 300),
        Block("compacted", "compacted · manual · 92k → 24k tokens", MON + 400),
        Block("recap", "Where things stand.", None),
        Block("you", "two", MON + DAY),
    ]
    laid = lay_out(blocks, 60)
    out = plain(laid.lines)
    assert [ln.strip() for ln in out] == [
        "─" * 22 + " Tuesday 10 Nov " + "─" * 22, "",
        "❯ one" + " " * 48 + "7:14 PM", "",
        "● ok", "",
        "← coordinator ASK · merge it",
        "▸ background: wait · completed",
        "→ reply DONE · merged", "",
        "✻ Worked for 4m 49s · 7:19 PM", "",
        "─── compacted · manual · 92k → 24k tokens · 7:20 PM ───".center(60, "─"), "",
        "※ recap: Where things stand.", "",
        "─" * 21 + " Wednesday 11 Nov " + "─" * 21, "",
        "❯ two" + " " * 48 + "7:14 PM",
    ]
    assert laid.anchors == [2, 6, 18]
    assert [laid.owner[i] for i in laid.anchors] == [0, 2, 8]


def test_bridge_lines_are_coloured_by_intent():
    def colour(intent):
        return lay_out([Block("bridge_in", "x", None, "peer", intent)], 40).lines[0][:11]
    assert colour("ASK") == "\x1b[38;5;214m" and colour("FYI") == "\x1b[38;5;80m\x1b" and colour("DONE") == "\x1b[38;5;114m"
    failed = lay_out([Block("event", "background: tests · exit 2", None, intent="fail")], 40).lines[0]
    assert failed.startswith("\x1b[38;5;174m✗ ")


def test_tool_calls_fold_and_expand():
    b = Block("tools", "ran 2 shell commands", calls=(("Run the tests", "$ pytest -q"), ("Bash", "$ " + "x" * 80)))
    assert plain(lay_out([b], 40).lines) == ["  ran 2 shell commands"]
    assert plain(lay_out([b], 40, detail=True).lines) == ["● Run the tests", "  ⎿  $ pytest -q", "● Bash",
                                                          "  ⎿  $ " + "x" * 32 + "…"]


NASTY = [
    Block("you", "界" * 30 + " a\tb " + "w" * 90, MON),
    Block("claude", "# H\n| a | 界界界界界界 |\n|---|---|\n| " + "x" * 70 + " | y |\n```\n" + "c" * 90 + "\n```\n- 界 **b** `c`\n> q"),
    Block("tools", "ran 1 shell command", calls=(("界" * 50, "$ " + "界" * 50),)),
    Block("bridge_in", "界" * 40, MON, "a-very-long-peer-name-that-goes-on-and-on", "ASK"),
    Block("bridge_out", "s " * 60, MON, "", "FYI"), Block("event", "e" * 100, MON, intent="fail"),
    Block("recap", "r " * 80, MON), Block("turn", "1h 2m", MON), Block("compacted", "compacted · auto", MON + DAY),
]


@pytest.mark.parametrize("detail", [False, True])
def test_every_line_fits_at_any_width(detail):
    for cols in [*range(1, 41), 80, 200]:
        laid = lay_out(NASTY, cols, detail)
        assert len(laid.lines) == len(laid.owner)
        too_wide = [ln for ln in plain(laid.lines) if cells(ln) > cols]
        assert not too_wide, (cols, too_wide[:2])
        assert all(0 <= a < len(laid.lines) for a in laid.anchors)
        for b in NASTY[:1] + NASTY[3:4]:
            assert cells(plain([pinned(b, cols)])[0]) <= cols


def test_a_block_that_cannot_be_drawn_falls_back_to_plain_text(monkeypatch):
    def boom(*_):
        raise ValueError("a table nobody expected")
    monkeypatch.setattr(transcript, "markdown", boom)
    laid = lay_out([Block("claude", "still **readable**"), Block("you", "next")], 40)
    assert plain(laid.lines)[0] == "still **readable**" and "❯ next" in plain(laid.lines)[2]


def test_pinned_line_names_the_prompt_above():
    out = plain([pinned(Block("you", "fix the flake in the ble suite today\nmore", MON), 30)])[0]
    assert out == "❯ fix the flake in th… 7:14 PM" and cells(out) == 30
    assert plain([pinned(Block("bridge_in", "merge it", MON, "coord", "ASK"), 30)])[0] == "← coord ASK · merge it"
