import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from switcher import host  # noqa: E402

if "sleep" in host.current().missing:  # the host says what a system lacks, and why
    pytest.skip(host.current().missing["sleep"], allow_module_level=True)

from helpers import make_paths  # noqa: E402

from switcher.sleep import SleepRecord, SleepStore, resume_command  # noqa: E402
from switcher.standin import handle_key, render  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
SINCE = 1794405720.0  # 14:02 UTC


def visible(line):
    return _ANSI.sub("", line)


def test_render_fits_small_pane():
    screen = "\n".join(f"\x1b[3{i % 8}m{str(i) * 200}\x1b[0m" for i in range(30))
    frame = render(screen, SINCE, "hello", 40, 10, SINCE + 60)
    lines = frame.split("\r\n")
    assert len(lines) <= 10
    assert all(len(visible(ln)) <= 40 for ln in lines), [len(visible(ln)) for ln in lines]
    assert visible(lines[-1]) == "> hello"
    assert "☾ asleep since" in visible(lines[-2])
    assert visible(lines[0]).startswith("2424")  # the bottom of the saved screen is what stays
    assert visible(lines[5]).startswith("2929")
    tiny = render(screen, SINCE, "x" * 100, 20, 3, SINCE)
    assert visible(tiny.split("\r\n")[-1]).endswith("x") and all(len(visible(ln)) <= 20 for ln in tiny.split("\r\n"))


def test_render_counts_wide_characters():
    frame = render("界" * 50, SINCE, "", 10, 10, SINCE)
    assert visible(frame.split("\r\n")[0]) == "界" * 5


def test_handle_key_editing():
    assert handle_key("", "h") == ("h", None)
    assert handle_key("hi", "\x7f") == ("h", None)
    assert handle_key("", "\x7f") == ("", None)
    assert handle_key("hi", "\r") == ("hi", "send")
    assert handle_key("", "\r") == ("", "empty")
    assert handle_key("hi", "\x1b") == ("hi", "empty")
    assert handle_key("hi", "\x03") == ("hi", None)  # ctrl-c does nothing, as in the placeholder
    assert handle_key("hi", "\x1b[A") == ("hi", None)  # an arrow key is not Esc
    assert handle_key("", "ab\rcd") == ("ab", "send")  # a paste that ends a line sends what came before it


def test_wake_command_quotes_message():
    rec = SleepRecord("a", "sid-a", SINCE, "/w/a", "claude", 1)
    msg = 'it\'s "$HOME"\nok'
    words = shlex.split(resume_command(rec, msg))
    # The message follows the id twice: once on the resume, once on the start that runs when there is nothing to resume.
    assert [words[i + 1] for i, w in enumerate(words) if w == "sid-a"] == [msg, msg + ";"]
    assert words[-3:] == ["};", "exec", "$SHELL"]


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")
def test_standin_wakes_on_tmux(tmp_path):
    sock = f"sw-si-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    state = tmp_path / "state"
    state.mkdir()
    paths = make_paths(state)
    work = tmp_path / "work"
    work.mkdir()
    out = tmp_path / "out.txt"
    store = SleepStore(paths.sleep_dir, paths.bridge_sessions_dir)
    store.write(SleepRecord("a", "sid-a", SINCE, str(work), "sh -c 'printf \"%s\\n\" \"$*\" > \"$OUT\"' x", 1), "old screen\n")
    env = (f"env OUT={shlex.quote(str(out))} SWITCHER_STATE_DIR={shlex.quote(str(state))} PYTHONPATH={shlex.quote(str(REPO))}"
           f" SHELL=/bin/sh {shlex.quote(sys.executable)} -m switcher asleep a")
    clean = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
    tmux = ["tmux", "-L", sock]
    try:
        subprocess.run([*tmux, "new-session", "-d", "-s", "t", "-x", "80", "-y", "24", env], check=True, env=clean)
        end = time.time() + 8
        while "asleep since" not in subprocess.run([*tmux, "capture-pane", "-p", "-t", "t"], capture_output=True,
                                                   text=True).stdout and time.time() < end:
            time.sleep(0.1)
        subprocess.run([*tmux, "send-keys", "-t", "t", "hi", "Enter"], check=True)
        while not (out.exists() and out.read_text().strip()) and time.time() < end:
            time.sleep(0.1)
        assert out.read_text().strip() == "-n a --resume sid-a hi"
        assert store.names() == set() and list(paths.sleep_dir.iterdir()) == []
        assert list(paths.bridge_sessions_dir.iterdir()) == []
    finally:
        subprocess.run([*tmux, "kill-session", "-t", "t"], capture_output=True)
        try:
            os.unlink(f"/tmp/tmux-{os.getuid()}/{sock}")
        except OSError:
            pass


def test_bracketed_paste_keeps_newlines_and_tabs():
    paste = "\x1b[200~line1\rline2\n\tx\x1b[201~"
    assert handle_key("say: ", paste) == ("say: line1\nline2\n\tx", None)
    assert handle_key("", paste + "\r") == ("line1\nline2\n\tx", "send")


def test_render_shows_a_multiline_draft_on_one_line():
    last = visible(render("", SINCE, "a\nb\tc", 40, 10, SINCE).split("\r\n")[-1])
    assert last == "> a⏎b c"


def test_complete_paste_waits_for_its_end():
    from switcher.standin import incomplete_paste
    assert incomplete_paste("\x1b[200~half")
    assert not incomplete_paste("\x1b[200~all\x1b[201~") and not incomplete_paste("plain")


def test_scroll_keys_and_wheel():
    from switcher.standin import BOTTOM, TOP, scroll_of
    assert scroll_of("\x1b[<64;5;5M", 20) == 3  # wheel up, as SGR mouse reports it
    assert scroll_of("\x1b[<65;5;5M\x1b[<65;5;5M", 20) == -6
    assert scroll_of("\x1b[5~", 20) == 20 and scroll_of("\x1b[6~", 20) == -20
    assert scroll_of("\x1b[H", 20) == TOP and scroll_of("\x1b[F", 20) == BOTTOM
    assert scroll_of("\x1b[<0;5;5M", 20) == 0 and scroll_of("hi", 20) == 0  # a click, or typing, scrolls nothing
    assert handle_key("hi", "\x1b[<64;5;5M\x1b[5~") == ("hi", None)  # and none of it is typed


def test_arrow_keys_jump_between_prompts_and_ctrl_o_is_not_typed():
    from switcher.standin import jumps_of
    assert jumps_of("\x1b[A") == 1 and jumps_of("\x1b[A\x1b[A\x1bOA") == 3 and jumps_of("\x1b[B\x1bOB") == -2
    assert jumps_of("\x1b[<64;5;5M") == 0 and jumps_of("hi") == 0
    assert handle_key("hi", "\x1b[A\x1bOA\x1bOB\x0f") == ("hi", None)  # application-mode arrows type nothing either


def test_an_escape_sequence_split_across_reads_is_not_a_bare_esc():
    from switcher.standin import partial_escape
    assert partial_escape("\x1b") and partial_escape("\x1b[") and partial_escape("\x1b[1;5") and partial_escape("\x1bO")
    assert partial_escape("hi\x1b[<64;5")
    assert not partial_escape("\x1b[A") and not partial_escape("hi") and not partial_escape("\x1b[<64;5;5M")


@pytest.fixture
def utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")  # the strip and the day lines show local time
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def _talk(n=12):
    from switcher.history import Block
    out = []
    for i in range(n):
        out += [Block("you", f"question {i}", SINCE + 60 * i), Block("tools", "ran 1 shell command", calls=(("Look", "$ ls"),)),
                Block("claude", "\n".join(f"answer {i} line {k}" for k in range(8)))]
    return out


def _frame(view, cols=100, rows=14):
    return [visible(ln) for ln in view.frame(SINCE, "", cols, rows).split("\r\n")]


def test_view_reads_the_conversation_only_when_first_scrolled(utc):
    from switcher.standin import View
    loads = []
    view = View("last screen\n", lambda: loads.append(1) or _talk())
    bottom = _frame(view)
    assert "last screen" in bottom and "↑ or wheel for history" in bottom[-2] and loads == []
    view.scroll(3, 100, 14)
    up = _frame(view)
    assert loads == [1] and "  answer 11 line 6" in up and "Wed 11 Nov 2:13 PM" in up[-2]
    view.scroll(3, 100, 14)
    assert loads == [1]
    assert "↑ or wheel" not in _frame(View("last screen\n"))[-2]  # no conversation file: no promise of one


def test_view_scrolls_to_both_ends_and_no_further(utc):
    from switcher.standin import BOTTOM, TOP, View
    view = View("s0\ns1\n", _talk)
    view.scroll(TOP, 100, 14)
    top = _frame(view)
    assert "Wednesday 11 Nov" in top[0] and "❯ question 0" in top[2]
    held = view.offset
    view.scroll(50, 100, 14)
    assert view.offset == held
    view.scroll(BOTTOM, 100, 14)
    assert view.offset == 0 and _frame(view)[8:10] == ["s0", "s1"]
    assert "last screen" in _frame(view)[7]


def test_arrows_put_each_prompt_at_the_top_and_down_past_the_newest_returns(utc):
    from switcher.standin import View
    view = View("s0\n", _talk)
    view.jump(1, 100, 14)
    assert _frame(view)[0].startswith("❯ question 11")
    view.jump(2, 100, 14)
    assert _frame(view)[0].startswith("❯ question 9")
    view.jump(-1, 100, 14)
    assert _frame(view)[0].startswith("❯ question 10")
    view.jump(-5, 100, 14)
    assert view.offset == 0
    view.jump(100, 100, 14)
    assert _frame(view)[0].startswith("❯ question 0")


def test_scrolled_into_a_reply_the_prompt_it_answers_stays_pinned(utc):
    from switcher.standin import View
    view = View("s0\n", _talk)
    view.jump(2, 100, 14)
    assert _frame(view)[0].startswith("❯ question 10")
    view.scroll(-4, 100, 14)  # down into the reply: the prompt itself has left the top
    lines = _frame(view)
    assert lines[0].startswith("❯ question 10") and "2:12 PM" in lines[0] and lines[1] == "  answer 10 line 1"
    assert "Wed 11 Nov 2:1" in lines[-2] and "↑↓ prompts" in lines[-2]


def test_ctrl_o_expands_tool_calls_and_keeps_your_place(utc):
    from switcher.standin import View
    view = View("s0\n", _talk)
    view.jump(3, 100, 14)
    assert _frame(view)[0].startswith("❯ question 9") and "  ran 1 shell command" in _frame(view)
    view.toggle_detail(100, 14)
    lines = _frame(view)
    assert lines[0].startswith("❯ question 9") and "● Look" in lines and "  ⎿  $ ls" in lines
    assert "^O folds tools" in lines[-2]
    view.toggle_detail(100, 14)
    assert _frame(view)[0].startswith("❯ question 9") and "● Look" not in _frame(view)


def test_resizing_keeps_your_place_and_every_line_fits(utc):
    from switcher.standin import View
    from switcher.transcript import cells
    view = View("s0\n", _talk)
    view.jump(4, 100, 14)
    assert _frame(view)[0].startswith("❯ question 8")
    lines = _frame(view, 25, 9)
    assert lines[0].startswith("❯ question 8") and all(cells(ln) <= 25 for ln in lines)
    for cols, rows in ((1, 1), (3, 4), (10, 5), (200, 60)):
        assert all(cells(ln) <= cols for ln in _frame(view, cols, rows))


def test_a_conversation_that_cannot_be_read_or_drawn_still_leaves_the_wake_prompt(monkeypatch, tmp_path):
    import switcher.standin as standin

    def boom(*_):
        raise TypeError("an entry shaped in a way nobody expected")
    view = standin.View("last screen\n", boom)
    view.scroll(3, 100, 14)
    assert "last screen" in _frame(view) and _frame(view)[-1] == "> "
    monkeypatch.setattr(standin, "lay_out", boom)
    view = standin.View("last screen\n", _talk)
    view.jump(1, 100, 14)
    assert "last screen" in _frame(view) and _frame(view)[-1] == "> "
    monkeypatch.setattr(standin, "find_transcript", boom)
    assert standin._loader(make_paths(tmp_path), "sid-a") is None


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")
def test_standin_scrolls_the_conversation_on_tmux(tmp_path):
    import json
    sock = f"sw-sh-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    state = tmp_path / "state"
    state.mkdir()
    paths = make_paths(state)
    (paths.projects_dir / "-w").mkdir(parents=True)
    long_reply = {"type": "assistant", "message": {"content": [
        {"type": "text", "text": "\n".join(f"line {k}" for k in range(60))}]}}
    turns = [long_reply] + [{"type": "user", "message": {"content": f"question {i}"}} for i in range(40)]
    (paths.projects_dir / "-w" / "sid-a.jsonl").write_text("".join(json.dumps(t) + "\n" for t in turns))
    store = SleepStore(paths.sleep_dir, paths.bridge_sessions_dir)
    store.write(SleepRecord("a", "sid-a", SINCE, str(tmp_path), "true", 1), "old screen\n")
    cmd = (f"env SWITCHER_STATE_DIR={shlex.quote(str(state))} PYTHONPATH={shlex.quote(str(REPO))}"
           f" {shlex.quote(sys.executable)} -m switcher asleep a")
    clean = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
    tmux = ["tmux", "-L", sock]

    def screen() -> str:
        return subprocess.run([*tmux, "capture-pane", "-p", "-t", "t"], capture_output=True, text=True).stdout

    def wait_for(text: str) -> str:
        end = time.time() + 8
        while text not in (out := screen()) and time.time() < end:
            time.sleep(0.1)
        return out

    try:
        subprocess.run([*tmux, "new-session", "-d", "-s", "t", "-x", "80", "-y", "24", cmd], check=True, env=clean)
        first = wait_for("wheel for history")
        assert "old screen" in first and "question 0" not in first
        for _ in range(9):  # 60 lines of reply and 40 turns; a page here is 18
            subprocess.run([*tmux, "send-keys", "-t", "t", "PPage"], check=True)
        assert wait_for("● line 0").splitlines()[0] == "● line 0"
        assert "prompts" in screen()
        for at in ("line 3", "line 6", "line 9", "line 12"):  # the wheel moves three lines a tick, every tick
            subprocess.run([*tmux, "send-keys", "-t", "t", "-l", "\x1b[<65;5;5M"], check=True)
            end = time.time() + 8
            while screen().splitlines()[0].strip() != at and time.time() < end:
                time.sleep(0.05)
            assert screen().splitlines()[0].strip() == at
        subprocess.run([*tmux, "send-keys", "-t", "t", "End"], check=True)
        assert "old screen" in wait_for("wheel for history")
        subprocess.run([*tmux, "send-keys", "-t", "t", "Up"], check=True)  # an arrow starts with Esc, which would wake it
        assert "❯ question 30" in wait_for("↑↓ prompts").splitlines()[0]  # the prompt just above what was showing
        subprocess.run([*tmux, "send-keys", "-t", "t", "C-o"], check=True)
        wait_for("^O folds")
        subprocess.run([*tmux, "send-keys", "-t", "t", "C-s"], check=True)
        assert "SUMMARY" in wait_for("SUMMARY")
        subprocess.run([*tmux, "send-keys", "-t", "t", "C-s"], check=True)
        assert "^S summary" in wait_for("^S summary")
        subprocess.run([*tmux, "send-keys", "-t", "t", "Down"], check=True)
        assert "old screen" in wait_for("wheel for history")
        # Redraws happen on the alternate screen, so none of them pile up in tmux's own scrollback.
        hist = subprocess.run([*tmux, "display", "-p", "-t", "t", "#{history_size}"], capture_output=True, text=True)
        assert hist.stdout.strip() == "0"
        assert store.names() == {"a"}  # scrolling never wakes it
        subprocess.run([*tmux, "send-keys", "-t", "t", "Escape"], check=True)  # a bare Esc still does
        end = time.time() + 8
        while store.names() and time.time() < end:
            time.sleep(0.05)
        assert store.names() == set()
    finally:
        subprocess.run([*tmux, "kill-session", "-t", "t"], capture_output=True)
        try:
            os.unlink(f"/tmp/tmux-{os.getuid()}/{sock}")
        except OSError:
            pass




def test_scrolling_moves_exactly_as_far_as_asked_inside_a_long_reply(utc):
    from switcher.history import Block
    from switcher.standin import TOP, View
    talk = [Block("you", "go", SINCE), Block("claude", "\n".join(f"line {k}" for k in range(200)))]
    view = View("s0\n", lambda: talk)
    view.scroll(TOP, 100, 14)
    highest = view.offset
    assert highest > 150
    for step in range(1, 11):
        view.scroll(-3, 100, 14)
        assert view.offset == highest - 3 * step
    assert _frame(view)[1] == "  line 27"  # the row under the pinned prompt
    view.scroll(1, 100, 14)
    assert view.offset == highest - 29
    steps = 0
    while view.offset and steps < 500:
        view.scroll(-3, 100, 14)
        steps += 1
    assert view.offset == 0 and steps == (highest - 29 + 2) // 3


def test_expanding_and_resizing_keep_the_line_you_were_reading(utc):
    from switcher.history import Block
    from switcher.standin import TOP, View
    talk = [Block("you", "go", SINCE), Block("tools", "ran 1 shell command", calls=(("Look", "$ ls"),) * 6),
            Block("claude", "\n".join(f"line {k}" for k in range(200)))]
    view = View("s0\n", lambda: talk)
    view.scroll(TOP, 100, 14)
    view.scroll(-60, 100, 14)
    reading = _frame(view)[1]
    assert reading.startswith("  line ")
    view.toggle_detail(100, 14)  # the tool calls above grow from one line to twelve
    assert _frame(view)[1] == reading
    assert _frame(view, 50, 9)[1] == reading
    assert _frame(view)[1] == reading


def test_ctrl_s_shows_a_summary_and_keeps_your_place(utc):
    from switcher.standin import View
    view = View("s0\n", _talk)
    view.jump(3, 100, 14)
    view.toggle_summary(100, 14)
    lines = _frame(view)
    assert lines[0].startswith("❯ question 9") and "SUMMARY" in lines[-2]
    assert "  ran 1 shell command" not in lines and "● answer 9 line 0" in lines
    from switcher.history import Block
    long = View("s0\n", lambda: [Block("you", "go", SINCE), Block("claude", "Done.\n\n" + "\n".join(f"row {k}" for k in range(30)))])
    long.toggle_summary(100, 14)
    shown = _frame(long)
    at = shown.index("● Done.")
    assert shown[at + 1] == "  … 31 more lines · ctrl+o shows them"  # cut at the gap, not part-way into what follows
    view.toggle_summary(100, 14)
    assert _frame(view)[0].startswith("❯ question 9") and "  ran 1 shell command" in _frame(view)
    fresh = View("s0\n", _talk)
    fresh.toggle_summary(100, 14)  # from the last screen it opens on the newest part of the summary
    assert _frame(fresh)[0].startswith("❯ question 11")
