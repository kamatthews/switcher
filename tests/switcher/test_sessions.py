import json
import os
import shutil
from pathlib import Path

import pytest

from switcher.sessions import Session, load_sessions, pane_id_from_target

ALIVE = lambda pid: pid != 999  # noqa: E731  (999 plays the dead process)


def write_session(d: Path, pid: int, sid: str, name: str, **over) -> None:
    rec = {
        "pid": pid, "sessionId": sid, "name": name, "cwd": f"/work/{name}", "tmux": "dev:@2.%8",
        "status": "shell", "statusUpdatedAt": 1792185339985, "updatedAt": 1792185339990,
    }
    rec.update(over)
    (d / f"{pid}.json").write_text(json.dumps(rec))


def write_status(d: Path, sid: str, model_id: str, pct: float) -> None:
    (d / f"{sid}.json").write_text(json.dumps({
        "session_id": sid, "model": {"id": model_id, "display_name": "x"},
        "context_window": {"used_percentage": pct, "context_window_size": 1000000},
    }))


def dirs(tmp_path):
    s, st = tmp_path / "sessions", tmp_path / "status"
    s.mkdir(); st.mkdir()
    return s, st


def test_pane_id_from_target():
    assert pane_id_from_target("dev:@2.%8") == "%8"
    assert pane_id_from_target(None) is None
    assert pane_id_from_target("garbage") is None


def test_load_joins_the_status_file_by_session_id(tmp_path):
    s, st = dirs(tmp_path)
    write_session(s, 100, "sid-a", "web-platform")
    write_status(st, "sid-a", "claude-sonnet-5-5", 20.0)
    [got] = load_sessions(s, st, pid_alive=ALIVE)
    assert got == Session(
        session_id="sid-a", name="web-platform", pid=100, cwd="/work/web-platform", pane_id="%8",
        status="shell", status_since=1792185339.985, updated_at=1792185339.99,
        model_id="claude-sonnet-5-5", ctx_pct=20.0, tmux_session="dev",
    )


def test_missing_status_file_gives_none_but_keeps_the_row(tmp_path):
    s, st = dirs(tmp_path)
    write_session(s, 100, "sid-a", "a")
    [got] = load_sessions(s, st, pid_alive=ALIVE)
    assert got.model_id is None and got.ctx_pct is None


def test_session_without_a_tmux_field_has_no_pane(tmp_path):
    s, st = dirs(tmp_path)
    write_session(s, 100, "sid-a", "a", tmux=None)
    [got] = load_sessions(s, st, pid_alive=ALIVE)
    assert got.pane_id is None


def test_skips_dead_pids_corrupt_json_and_non_json_neighbours(tmp_path):
    s, st = dirs(tmp_path)
    write_session(s, 100, "sid-a", "alive")
    write_session(s, 999, "sid-b", "dead")
    (s / "4242.pid").write_text("4242")
    (s / "x.cursor").write_text("12")
    (s / "7.json").write_text('{"pid":')
    (s / "8.json").write_text('{"name": "no pid or session id"}')
    assert [x.name for x in load_sessions(s, st, pid_alive=ALIVE)] == ["alive"]


def test_corrupt_status_file_is_treated_as_missing(tmp_path):
    s, st = dirs(tmp_path)
    write_session(s, 100, "sid-a", "a")
    (st / "sid-a.json").write_text('{"model":')
    [got] = load_sessions(s, st, pid_alive=ALIVE)
    assert got.model_id is None


def test_duplicate_names_stay_separate_sessions(tmp_path):
    s, st = dirs(tmp_path)
    write_session(s, 100, "sid-a", "same")
    write_session(s, 101, "sid-b", "same")
    assert sorted(x.session_id for x in load_sessions(s, st, pid_alive=ALIVE)) == ["sid-a", "sid-b"]


def test_unnamed_session_falls_back_to_its_folder_name(tmp_path):
    s, st = dirs(tmp_path)
    write_session(s, 100, "sid-a", "", cwd="/work/some-project")
    [got] = load_sessions(s, st, pid_alive=ALIVE)
    assert got.name == "some-project"


def test_odd_field_types_never_crash_the_loader(tmp_path):
    # Files are written by Claude Code, which can change a field or write null mid-startup; one must not take the list down.
    s, st = dirs(tmp_path)
    (s / "100.json").write_text(json.dumps({
        "pid": 100, "sessionId": "sid-a", "name": 7, "cwd": None, "tmux": None,
        "status": 5, "statusUpdatedAt": None, "updatedAt": "soon",
    }))
    (st / "sid-a.json").write_text(json.dumps({"model": {"id": 123}, "context_window": {"used_percentage": "32.5"}}))
    [got] = load_sessions(s, st, pid_alive=ALIVE)
    assert (got.status_since, got.updated_at, got.status) == (0.0, 0.0, "shell")
    assert (got.model_id, got.ctx_pct, got.name, got.cwd) == (None, None, "sid-a", "")


def test_missing_directories_give_an_empty_list(tmp_path):
    assert load_sessions(tmp_path / "nope", tmp_path / "nada", pid_alive=ALIVE) == []


def test_end_session_stops_a_process_that_honours_sigterm():
    import subprocess
    from switcher import host
    from switcher.sessions import end_session
    p = subprocess.Popen(["sleep", "60"])
    try:
        assert end_session(p.pid, wait_s=5)
        assert not host.current().processes().alive(p.pid)
    finally:
        p.kill()
        p.wait()


def test_end_session_of_a_process_already_gone_is_done():
    from switcher.sessions import end_session
    assert end_session(2**22 + 12345, wait_s=0.1)  # above the default pid_max, so never a real process


@pytest.mark.skipif(os.name == "nt", reason="Windows has no SIGTERM to ignore")
def test_end_session_reports_a_process_that_ignores_sigterm():
    import subprocess
    import time
    from switcher.sessions import end_session
    p = subprocess.Popen(["sh", "-c", "trap '' TERM; while :; do sleep 0.1; done"])
    try:
        time.sleep(0.2)  # let the trap be set before the signal arrives
        assert not end_session(p.pid, wait_s=0.5)
    finally:
        p.kill()
        p.wait()


def test_the_name_source_is_kept(tmp_path):
    s, st = dirs(tmp_path)
    write_session(s, 1, "sid-a", "a-d9", nameSource="derived")
    assert load_sessions(s, st, ALIVE)[0].name_source == "derived"


def _conversation(tmp_path, sid, *records):
    d = tmp_path / "projects" / "-home-x"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.jsonl").write_text("".join(r if isinstance(r, str) else json.dumps(r) + "\n" for r in records))


def test_conversation_title_is_the_last_rename(tmp_path):
    from switcher.sessions import conversation_title
    _conversation(tmp_path, "sid-a",
                  {"type": "custom-title", "customTitle": "old", "sessionId": "sid-a"},
                  {"type": "user", "message": "mentions \"custom-title\" in passing"},
                  "not json but has \"custom-title\" in it\n",
                  {"type": "custom-title", "customTitle": "pinewood", "sessionId": "sid-a"})
    assert conversation_title(tmp_path / "projects", "sid-a") == "pinewood"
    assert conversation_title(tmp_path / "projects", "sid-missing") is None


def test_a_derived_name_gives_way_to_the_rename_but_a_user_name_does_not(tmp_path):
    from switcher.sessions import with_titles
    s, st = dirs(tmp_path)
    write_session(s, 1, "sid-a", "pinewood-d9", nameSource="derived")
    write_session(s, 2, "sid-b", "my-app", nameSource="user")
    write_session(s, 3, "sid-c", "fresh-d1", nameSource="derived")  # never renamed: keeps its derived name
    _conversation(tmp_path, "sid-a", {"type": "custom-title", "customTitle": "pinewood"})
    _conversation(tmp_path, "sid-b", {"type": "custom-title", "customTitle": "something-else"})
    titled = with_titles(load_sessions(s, st, ALIVE), tmp_path / "projects")
    assert sorted(x.name for x in titled) == ["fresh-d1", "my-app", "pinewood"]


def test_a_background_session_is_marked_as_one(tmp_path):
    s, st = dirs(tmp_path)
    write_session(s, 100, "sid-a", "a", kind="bg")
    write_session(s, 101, "sid-b", "b", kind="interactive")
    write_session(s, 102, "sid-c", "c")
    assert [x.background for x in load_sessions(s, st, pid_alive=ALIVE)] == [True, False, False]


def test_end_background_session_stops_it_through_claude_by_its_job_id():
    from switcher.sessions import end_background_session
    ran = []

    class Done:
        returncode = 0

    ok = end_background_session("f8d61dc7-3ad6-40e3-bc3c-caf3733f3379", 4242,
                                run=lambda argv: ran.append(argv) or Done(), alive=lambda pid: False)
    assert ok and ran == [["claude", "stop", "f8d61dc7"]]


def test_end_background_session_reports_a_failed_stop_and_never_signals_the_process(monkeypatch):
    import os
    from switcher.sessions import end_background_session

    class Failed:
        returncode = 1

    monkeypatch.setattr(os, "kill", lambda *a: pytest.fail("a signal would only make the background service relaunch it"))
    assert not end_background_session("f8d61dc7-0000", 4242, run=lambda argv: Failed(), alive=lambda pid: True)


def test_end_background_session_without_claude_on_path_reports_failure():
    from switcher.sessions import end_background_session

    def missing(argv):
        raise FileNotFoundError("claude")

    assert not end_background_session("f8d61dc7-0000", 4242, run=missing, alive=lambda pid: True)
