import dataclasses
import os
import uuid
from pathlib import Path

import pytest

from helpers import FakeTmux, make_paths, pane
from switcher.__main__ import _run_ctl
from switcher.wake import WakeListener, poke


@pytest.fixture
def sock():
    # pytest's tmp_path can exceed the 107-byte AF_UNIX path limit, so sockets live directly in /tmp.
    path = Path(f"/tmp/sw-{os.getpid()}-{uuid.uuid4().hex[:8]}.sock")
    yield path
    path.unlink(missing_ok=True)


def test_a_poke_is_seen_once_then_the_listener_is_quiet(sock):
    listener = WakeListener(sock)
    try:
        assert listener.drain() is False
        poke(sock)
        assert listener.drain() is True
        assert listener.drain() is False
    finally:
        listener.close()


def test_many_pokes_are_drained_in_one_call(sock):
    listener = WakeListener(sock)
    try:
        for _ in range(5):
            poke(sock)
        assert listener.drain() is True
        assert listener.drain() is False
    finally:
        listener.close()


def test_a_command_arrives_with_its_words_and_a_plain_poke_as_empty_words(sock):
    listener = WakeListener(sock)
    try:
        poke(sock, "down")
        poke(sock)
        poke(sock, "demote some agent with a long name")
        assert listener.take() == ["down", "", "demote some agent with a long name"]
        assert listener.take() == []
    finally:
        listener.close()


def test_poke_says_whether_the_list_was_listening(sock):
    assert poke(sock) is False
    listener = WakeListener(sock)
    try:
        assert poke(sock) is True
    finally:
        listener.close()


def test_poke_with_no_file_returns_quietly(sock):
    poke(sock)


def test_poke_with_no_listener_returns_quietly(sock):
    listener = WakeListener(sock)
    listener.close()
    sock.touch()  # a file is left behind but nothing is bound to it
    poke(sock)


def test_poke_to_a_missing_directory_returns_quietly():
    poke(Path(f"/tmp/sw-missing-{uuid.uuid4().hex}/wake.sock"))


def test_poke_to_a_path_over_the_socket_limit_returns_quietly(tmp_path):
    poke(tmp_path / ("d" * 120) / "wake.sock")


def test_a_stale_regular_file_is_replaced(sock):
    sock.write_text("left over from a crash")
    listener = WakeListener(sock)
    try:
        poke(sock)
        assert listener.drain() is True
    finally:
        listener.close()


def test_close_removes_the_file(sock):
    listener = WakeListener(sock)
    assert sock.exists()
    listener.close()
    assert not sock.exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows listens on a port; a long path is fine")
def test_binding_a_path_over_the_socket_limit_raises_oserror(tmp_path):
    with pytest.raises(OSError):
        WakeListener(tmp_path / ("d" * 120) / "wake.sock")


def _short_paths(tmp_path, sock):
    return dataclasses.replace(make_paths(tmp_path), wake_socket=sock)


def test_a_chord_wakes_the_list(tmp_path, sock):
    paths = _short_paths(tmp_path, sock)
    listener = WakeListener(sock)
    try:
        tmux = FakeTmux([pane("%1", role="list")])
        tmux.list_focused = False
        assert _run_ctl(["focus-list"], tmux, paths) == 0
        assert listener.drain() is True
    finally:
        listener.close()


def test_a_failing_chord_still_wakes_the_list(tmp_path, sock):
    paths = _short_paths(tmp_path, sock)
    listener = WakeListener(sock)
    try:
        assert _run_ctl(["select", "nobody"], FakeTmux([]), paths) == 1
        assert listener.drain() is True
    finally:
        listener.close()


def test_a_chord_that_raises_still_wakes_the_list(tmp_path, sock, monkeypatch):
    from switcher import ctl
    from switcher.tmuxctl import TmuxError

    def boom(*args, **kwargs):
        raise TmuxError("pane gone")

    monkeypatch.setattr(ctl, "focus_list", boom)
    paths = _short_paths(tmp_path, sock)
    listener = WakeListener(sock)
    try:
        with pytest.raises(TmuxError):
            _run_ctl(["focus-list"], FakeTmux([]), paths)
        assert listener.drain() is True
    finally:
        listener.close()


def test_a_chord_with_no_list_listening_is_unaffected(tmp_path, sock):
    paths = _short_paths(tmp_path, sock)
    assert _run_ctl(["focus-list"], FakeTmux([pane("%1", role="list")]), paths) == 0


def test_the_down_chord_in_the_list_asks_it_to_move_down_and_elsewhere_only_focuses_it(tmp_path, sock):
    paths = _short_paths(tmp_path, sock)
    listener = WakeListener(sock)
    try:
        tmux = FakeTmux([pane("%1", role="list")])
        tmux.list_focused = False
        _run_ctl(["focus-list"], tmux, paths)
        first = listener.take()
        tmux.list_focused = True
        _run_ctl(["focus-list"], tmux, paths)
        second = listener.take()
    finally:
        listener.close()
    assert tmux.focused == ["%1"]  # only the first press: the second finds the list already focused
    assert "down" not in first and "down" in second
