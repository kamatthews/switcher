import os
from pathlib import Path

import pytest

from helpers import FakeTmux

from switcher.attention import HintCache, Notifier, waiting_hint
from switcher.host.linux import notify as notify_send
from switcher.host.macos import notify as osascript_notify
from switcher.ordering import Row
from switcher.sessions import Session

SCREENS = Path(__file__).parent / "screens"


def screen(name: str) -> str:
    return (SCREENS / name).read_text(encoding="utf-8")


def row(name: str, state: str, pane: str | None = None) -> Row:
    s = Session(session_id=f"sid-{name}", name=name, pid=1, cwd="/w", pane_id=pane, status="shell", status_since=0.0,
                updated_at=0.0, model_id=None, ctx_pct=None)
    return Row(s, state, 0.0, "", "", False)


# --- waiting_hint -----------------------------------------------------------------------------------------------

def test_permission_prompt_gives_its_question_line():
    assert waiting_hint(screen("permission_prompt.txt")) == "Do you want to create hello.txt?"


def test_ask_user_question_gives_the_question_not_the_options():
    assert waiting_hint(screen("ask_user_question.txt")) == "Do you prefer tea or coffee?"


def test_idle_prompt_screens_give_none():
    assert waiting_hint(screen("idle_prompt.txt")) is None
    assert waiting_hint(screen("idle_fresh.txt")) is None


def test_trust_dialog_gives_none_because_no_line_ends_in_a_question_mark():
    assert waiting_hint(screen("trust_dialog.txt")) is None


def test_hint_strips_box_drawing_and_the_prompt_arrow_and_takes_the_lowest_question():
    text = "│ Earlier question?   │\n│ ❯ Proceed with the change? │\n╰────╯\n"
    assert waiting_hint(text) == "Proceed with the change?"


def test_hint_ignores_lines_of_three_characters_or_fewer():
    assert waiting_hint("Real question here?\nOk?\n") == "Real question here?"
    assert waiting_hint("Ok?\n") is None


def test_hint_is_cut_to_80_characters():
    hint = waiting_hint("x" * 200 + "?\n")
    assert hint is not None and len(hint) == 80


def test_empty_screen_gives_none():
    assert waiting_hint("") is None


# --- HintCache --------------------------------------------------------------------------------------------------

class CountingTmux(FakeTmux):
    def __init__(self, screens: dict[str, str]) -> None:
        super().__init__([], screens=screens)
        self.captured: list[str] = []

    def capture(self, pane_id: str) -> str:
        self.captured.append(pane_id)
        return super().capture(pane_id)


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def test_hints_only_cover_waiting_rows_with_a_pane_and_a_question():
    tmux = CountingTmux({"%1": screen("permission_prompt.txt"), "%2": screen("ask_user_question.txt"),
                         "%3": screen("idle_prompt.txt")})
    cache = HintCache(tmux, clock=Clock())
    rows = [row("a", "waiting", "%1"), row("b", "working", "%2"), row("c", "waiting", None), row("d", "waiting", "%3")]
    assert cache.hints(rows) == {"a": "Do you want to create hello.txt?"}
    assert tmux.captured == ["%1", "%3"]


def test_a_pane_is_captured_at_most_once_per_refresh_interval():
    tmux = CountingTmux({"%1": screen("permission_prompt.txt")})
    clock = Clock()
    cache = HintCache(tmux, refresh_s=2.0, clock=clock)
    rows = [row("a", "waiting", "%1")]
    cache.hints(rows)
    clock.t += 1.9
    assert cache.hints(rows) == {"a": "Do you want to create hello.txt?"}
    assert tmux.captured == ["%1"]
    clock.t += 0.2
    cache.hints(rows)
    assert tmux.captured == ["%1", "%1"]


def test_a_changed_screen_shows_up_after_the_refresh():
    tmux = CountingTmux({"%1": screen("permission_prompt.txt")})
    clock = Clock()
    cache = HintCache(tmux, refresh_s=2.0, clock=clock)
    rows = [row("a", "waiting", "%1")]
    cache.hints(rows)
    tmux._screens["%1"] = screen("ask_user_question.txt")
    clock.t += 2.0
    assert cache.hints(rows) == {"a": "Do you prefer tea or coffee?"}


def test_a_pane_that_stopped_waiting_is_captured_fresh_when_it_waits_again():
    tmux = CountingTmux({"%1": screen("permission_prompt.txt")})
    clock = Clock()
    cache = HintCache(tmux, refresh_s=2.0, clock=clock)
    cache.hints([row("a", "waiting", "%1")])
    cache.hints([row("a", "working", "%1")])
    clock.t += 0.5
    cache.hints([row("a", "waiting", "%1")])
    assert tmux.captured == ["%1", "%1"]


# --- Notifier ---------------------------------------------------------------------------------------------------

class Sent:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, title: str, body: str) -> None:
        self.calls.append((title, body))


def test_first_update_only_records_states():
    sent = Sent()
    n = Notifier(send=sent)
    assert n.update([row("a", "waiting", "%1")], None, True) == []
    assert sent.calls == []


def test_notifies_once_when_a_row_changes_into_waiting_and_not_while_it_stays_waiting():
    sent = Sent()
    n = Notifier(send=sent)
    n.update([row("a", "working", "%1")], None, True)
    assert n.update([row("a", "waiting", "%1")], None, True) == ["a"]
    assert n.update([row("a", "waiting", "%1")], None, True) == []
    assert sent.calls == [("a is waiting", "")]


def test_notifies_again_after_it_stopped_waiting_and_waits_a_second_time():
    sent = Sent()
    n = Notifier(send=sent)
    n.update([row("a", "idle", "%1")], None, True)
    n.update([row("a", "waiting", "%1")], None, True)
    n.update([row("a", "working", "%1")], None, True)
    assert n.update([row("a", "waiting", "%1")], None, True) == ["a"]
    assert len(sent.calls) == 2


def test_body_is_the_hint_when_one_is_given():
    sent = Sent()
    n = Notifier(send=sent)
    n.update([row("a", "working", "%1")], None, True)
    n.update([row("a", "waiting", "%1")], None, True, hints={"a": "Do you want to create hello.txt?"})
    assert sent.calls == [("a is waiting", "Do you want to create hello.txt?")]


def test_never_notifies_for_the_committed_pane():
    sent = Sent()
    n = Notifier(send=sent)
    n.update([row("a", "working", "%1"), row("b", "working", "%2")], "%1", True)
    assert n.update([row("a", "waiting", "%1"), row("b", "waiting", "%2")], "%1", True) == ["b"]


def test_a_row_without_a_pane_is_not_mistaken_for_the_committed_pane():
    sent = Sent()
    n = Notifier(send=sent)
    n.update([row("a", "working", None)], None, True)
    assert n.update([row("a", "waiting", None)], None, True) == ["a"]


def test_never_notifies_when_disabled_and_does_not_replay_when_enabled_later():
    sent = Sent()
    n = Notifier(send=sent)
    n.update([row("a", "working", "%1")], None, False)
    assert n.update([row("a", "waiting", "%1")], None, False) == []
    assert n.update([row("a", "waiting", "%1")], None, True) == []
    assert sent.calls == []


def test_a_row_that_disappears_and_returns_still_waiting_is_not_announced_twice():
    sent = Sent()
    n = Notifier(send=sent)
    n.update([row("a", "working", "%1")], None, True)
    n.update([row("a", "waiting", "%1")], None, True)
    n.update([], None, True)
    assert n.update([row("a", "waiting", "%1")], None, True) == []


# --- notify_send ------------------------------------------------------------------------------------------------

def test_notify_send_without_the_program_does_not_raise(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    notify_send("a is waiting", "body")


def test_notify_send_swallows_a_failing_exit(monkeypatch, tmp_path):
    fake = tmp_path / "notify-send"
    fake.write_text("#!/bin/sh\nexit 3\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    notify_send("a is waiting", "body")


def test_notify_send_passes_app_name_title_and_body(monkeypatch, tmp_path):
    out = tmp_path / "argv"
    fake = tmp_path / "notify-send"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {out}\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    notify_send("a is waiting", "- body?")
    assert out.read_text().splitlines() == ["-a", "switcher", "--", "a is waiting", "- body?"]


# --- osascript_notify (macOS) -----------------------------------------------------------------------------------

def test_osascript_notify_without_the_program_does_not_raise(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    osascript_notify("a is waiting", "body")


def test_osascript_notify_passes_title_and_body_as_arguments_not_script(monkeypatch, tmp_path):
    out = tmp_path / "argv"
    fake = tmp_path / "osascript"
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {out}\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    osascript_notify('a "is" waiting', "- body?")
    argv = out.read_text().splitlines()
    assert argv[-3:] == ["--", 'a "is" waiting', "- body?"]
    assert not any("waiting" in a for a in argv[:-3])
