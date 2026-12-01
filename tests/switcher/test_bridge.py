import json
from datetime import datetime, timezone

from switcher.bridge import BridgeEvent, BridgeTail


def epoch(iso: str) -> float:
    return datetime.fromisoformat(iso).astimezone(timezone.utc).timestamp()


def line(ts="2026-10-16T21:14:28Z", frm="alice/web-platform", to=("alice/worker-two",)) -> str:
    return json.dumps({"id": "1", "ts": ts, "thread": "t", "from": frm, "to": list(to)}) + "\n"


def test_parses_an_event_and_strips_the_user_prefix(tmp_path):
    log = tmp_path / "log.jsonl"
    log.write_text(line())
    assert BridgeTail(log).poll() == [
        BridgeEvent(ts=epoch("2026-10-16T21:14:28+00:00"), sender="web-platform", recipients=("worker-two",))
    ]


def test_second_poll_returns_only_new_lines(tmp_path):
    log = tmp_path / "log.jsonl"
    log.write_text(line())
    tail = BridgeTail(log)
    tail.poll()
    assert tail.poll() == []
    with log.open("a") as f:
        f.write(line(frm="alice/a", to=("alice/b", "alice/c")))
    [ev] = tail.poll()
    assert (ev.sender, ev.recipients) == ("a", ("b", "c"))


def test_partial_line_waits_for_its_newline(tmp_path):
    log = tmp_path / "log.jsonl"
    full = line()
    log.write_text(full[:30])
    tail = BridgeTail(log)
    assert tail.poll() == []
    with log.open("a") as f:
        f.write(full[30:])
    assert len(tail.poll()) == 1


def test_truncated_file_resets_instead_of_crashing(tmp_path):
    log = tmp_path / "log.jsonl"
    log.write_text(line() + line())
    tail = BridgeTail(log)
    assert len(tail.poll()) == 2
    log.write_text(line(frm="alice/new"))  # shorter than before: the log was rotated
    [ev] = tail.poll()
    assert ev.sender == "new"


def test_events_older_than_since_are_ignored(tmp_path):
    log = tmp_path / "log.jsonl"
    log.write_text(line(ts="2026-10-16T20:00:00Z", frm="alice/old") + line(ts="2026-10-16T21:00:00Z", frm="alice/new"))
    got = BridgeTail(log, since=epoch("2026-10-16T20:30:00+00:00")).poll()
    assert [e.sender for e in got] == ["new"]


def test_garbage_lines_and_missing_file_are_skipped(tmp_path):
    log = tmp_path / "log.jsonl"
    assert BridgeTail(log).poll() == []
    log.write_text("not json\n" + '{"ts": "2026-10-16T21:14:28Z"}\n' + line(frm="alice/ok"))
    assert [e.sender for e in BridgeTail(log).poll()] == ["ok"]


def test_first_poll_reads_only_the_last_256_kib(tmp_path):
    log = tmp_path / "log.jsonl"
    filler = "x" * 99 + "\n"
    log.write_text(line(frm="alice/ancient") + filler * 3000 + line(frm="alice/recent"))
    assert [e.sender for e in BridgeTail(log).poll()] == ["recent"]


def test_bridge_event_carries_intent(tmp_path):
    log = tmp_path / "log.jsonl"
    rec = json.loads(line())
    log.write_text(json.dumps({**rec, "intent": "ASK"}) + "\n" + json.dumps({**rec, "intent": "FYI", "wake": "sub-1"})
                   + "\n" + line())
    evs = BridgeTail(log).poll()
    assert [(e.intent, e.wake) for e in evs] == [("ASK", None), ("FYI", "sub-1"), ("", None)]
