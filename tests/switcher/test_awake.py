import time

import pytest

from switcher.awake import DEFAULT_S, AwakeFlags, parse_duration, run_awake
from switcher.tmuxctl import PaneInfo
from helpers import make_paths

NOW = 1794405720.0  # 2026-11-11 14:02 UTC


class FakeTmux:
    def panes(self, session):
        return [PaneInfo("%5", "@1", "w", "a", ""), PaneInfo("%6", "@1", "ui", "", "list")]


def test_parse_duration():
    assert parse_duration("4h") == 14400
    assert parse_duration("90m") == 5400
    assert parse_duration("30s") == 30
    assert parse_duration("1h30m") == 5400
    assert DEFAULT_S == 14400
    for bad in ("x", "", "4", "h", "-1h"):
        with pytest.raises(ValueError):
            parse_duration(bad)


def test_flag_expires(tmp_path):
    flags = AwakeFlags(tmp_path / "awake.json")
    flags.set("a", NOW + 10, now=NOW)
    assert AwakeFlags(tmp_path / "awake.json").is_awake("a", NOW + 5)
    assert not flags.is_awake("a", NOW + 11)
    assert not flags.is_awake("b", NOW)
    flags.set("b", NOW + 100, now=NOW)
    flags.clear("b", now=NOW)
    assert not flags.is_awake("b", NOW)


@pytest.fixture
def utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_run_awake_finds_agent_by_pane(tmp_path, utc):
    paths = make_paths(tmp_path)
    code, msg = run_awake(["2h"], {"TMUX_PANE": "%5"}, FakeTmux(), paths, NOW)
    assert (code, msg) == (0, "a stays awake until 16:02")
    assert AwakeFlags(paths.awake_file).is_awake("a", NOW + 7000)
    code, msg = run_awake([], {"TMUX_PANE": "%5"}, FakeTmux(), paths, NOW)
    assert AwakeFlags(paths.awake_file).is_awake("a", NOW + DEFAULT_S - 1)


def test_run_awake_off(tmp_path):
    paths = make_paths(tmp_path)
    run_awake([], {"TMUX_PANE": "%5"}, FakeTmux(), paths, NOW)
    assert run_awake(["off"], {"TMUX_PANE": "%5"}, FakeTmux(), paths, NOW) == (0, "a can sleep again")
    assert not AwakeFlags(paths.awake_file).is_awake("a", NOW)


def test_run_awake_outside_switcher(tmp_path):
    paths = make_paths(tmp_path)
    for env in ({}, {"TMUX_PANE": "%6"}, {"TMUX_PANE": "%99"}):
        assert run_awake([], env, FakeTmux(), paths, NOW) == (1, "not in the switcher; nothing to keep awake")
    assert not paths.awake_file.exists()


def test_run_awake_bad_duration(tmp_path):
    code, msg = run_awake(["soon"], {"TMUX_PANE": "%5"}, FakeTmux(), make_paths(tmp_path), NOW)
    assert code == 2 and "soon" in msg
