import json

from switcher.history import Block, blocks_of, clean, find_transcript, load_history, read_entries

T0 = "2026-11-10T19:14:00.000Z"
E0 = 1794338040.0


def user(content, **extra):
    return {"type": "user", "message": {"role": "user", "content": content}, **extra}


def assistant(*parts, **extra):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(parts)}, **extra}


def text(s):
    return {"type": "text", "text": s}


def tool(name, **args):
    return {"type": "tool_use", "id": f"t-{name}", "name": name, "input": args}


def result():
    return user([{"type": "tool_result", "tool_use_id": "t", "content": "lots of output"}], toolUseResult={})


def system(subtype, **extra):
    return {"type": "system", "subtype": subtype, **extra}


def notification(summary, event=None):
    body = f"<task-notification>\n<task-id>b1</task-id>\n<summary>{summary}</summary>\n"
    if event is not None:
        body += f"<event>{event}</event>\nIf this event is something the user would act on now, send a PushNotification.\n"
    return user(body + "</task-notification>")


def shown(blocks):
    return [(b.kind, b.text) for b in blocks]


def test_prompts_and_replies_with_tool_calls_collapsed_between_them():
    entries = [
        user("fix the flake", timestamp=T0),
        assistant({"type": "thinking", "thinking": "hmm", "signature": "x"}),
        assistant(tool("Bash", command="pytest -q", description="Run the tests")), result(),
        assistant(tool("Bash", command="git status"), tool("Read", file_path="/w/a.py")), result(), result(),
        assistant(text("Fixed it.")),
    ]
    blocks = blocks_of(entries)
    assert shown(blocks) == [("you", "fix the flake"), ("tools", "ran 2 shell commands, read 1 file"),
                             ("claude", "Fixed it.")]
    assert blocks[0].ts == E0
    assert blocks[1].calls == (("Run the tests", "$ pytest -q"), ("Bash", "$ git status"), ("Read", "/w/a.py"))


def test_edits_are_named_and_other_tools_counted():
    entries = [assistant(tool("Read", file_path="/a"), tool("Read", file_path="/b"), tool("Edit", file_path="/w/x.py"),
                         tool("Write", file_path="/w/y.py"), tool("Edit", file_path="/w/x.py"), tool("Grep", pattern="foo"),
                         tool("Agent", description="look"), tool("mcp__dev__list_runs", station_id="s1"))]
    blocks = blocks_of(entries)
    assert shown(blocks) == [("tools", "read 2 files, edited x.py, y.py, searched 1 time, ran 1 agent, used 1 other tool")]
    assert blocks[0].calls[-1] == ("dev · list_runs", "s1")
    many = [assistant(*(tool("Edit", file_path=f"/w/f{i}.py") for i in range(5)))]
    assert shown(blocks_of(many)) == [("tools", "edited f0.py, f1.py, f2.py +2 more")]


def test_noise_is_left_out():
    entries = [
        user("<local-command-caveat>The command below</local-command-caveat>", isMeta=True),
        user("<local-command-stdout>Compacted</local-command-stdout>"),
        user("<system-reminder>be good</system-reminder>"),
        user("from a subagent", isSidechain=True),
        assistant(text("subagent reply"), isSidechain=True),
        system("stop_hook_summary"), system("informational", content="x"),
        {"type": "api-request-blob", "blob": "x" * 50},
    ]
    assert blocks_of(entries) == []


def test_bridge_messages_in_and_out():
    send = ('bash "$(cat "${BRIDGE_BUS:-$HOME/.claude/bridge}/.bridge-root")/bridge" send --to "alice/web-platform" '
            '--thread "12-345" --intent "FYI" --subject "ble: catch-up \\"done\\"" <<\'BRIDGE_BODY\'\nFYI: body\nBRIDGE_BODY')
    reply = 'bash "$(cat "$HOME/.claude/bridge/.bridge-root")/bridge" reply --intent "DONE" --subject "DONE: merged" --body "x"'
    inbox = 'bash "$(cat "$HOME/.claude/bridge/.bridge-root")/bridge" inbox 2>&1 | tail -60'
    entries = [
        notification('Monitor event: "bridge watcher"',
                     "📬 17926493234080833843810df62 from alice/coordinator (ASK): ASK: merge ble MR 12 &amp; tag"),
        assistant(tool("Bash", command=inbox), tool("Bash", command=send)),
        assistant(tool("Bash", command=reply)),
    ]
    assert blocks_of(entries) == [
        Block("bridge_in", "merge ble MR 12 & tag", None, "coordinator", "ASK"),
        Block("tools", "ran 1 shell command", None, calls=(("Bash", "$ " + inbox),)),
        Block("bridge_out", 'ble: catch-up "done"', None, "web-platform", "FYI"),
        Block("bridge_out", "merged", None, "", "DONE"),
    ]


def test_a_bridge_peer_name_is_made_safe_to_draw():
    sent = 'bash "$B/bridge" send --to "alice/odd\x1b[2Jname" --intent "FYI" --subject "s"'
    assert blocks_of([assistant(tool("Bash", command=sent))])[0].who == "oddname"


def test_a_bridge_command_that_cannot_be_read_stays_a_shell_command():
    odd = 'bash "$B/bridge" send --to "$WHO" --intent "$INTENT" --subject "$S"'
    assert shown(blocks_of([assistant(tool("Bash", command=odd))])) == [("tools", "ran 1 shell command")]


def test_other_notifications_are_events():
    entries = [
        notification('Background command "Wait for the push pipeline" completed (exit code 0)'),
        notification('Background command "Run tests &amp;&amp; lint" completed (exit code 2)'),
        notification('Monitor event: "ci watcher"', "pipeline 42 passed\nmore"),
        user("[Request interrupted by user]"),
    ]
    assert blocks_of(entries) == [
        Block("event", "background: Wait for the push pipeline · completed"),
        Block("event", "background: Run tests && lint · exit 2", intent="fail"),
        Block("event", "ci watcher: pipeline 42 passed"),
        Block("event", "interrupted", intent="fail"),
    ]


def test_recaps_and_turn_times():
    entries = [
        system("turn_duration", durationMs=289177, timestamp=T0),
        system("turn_duration", durationMs=4000), system("turn_duration", durationMs=3_840_000),
        system("away_summary", content="Moving ble onto 2.13.0; pushed. (disable recaps in /config)"),
    ]
    assert shown(blocks_of(entries)) == [("turn", "4m 49s"), ("turn", "4s"), ("turn", "1h 4m"),
                                         ("recap", "Moving ble onto 2.13.0; pushed.")]
    assert blocks_of(entries)[0].ts == E0


def test_compaction_is_a_marker_with_what_it_did():
    cmd = "<command-name>/compact</command-name>\n<command-message>compact</command-message>\n<command-args></command-args>"
    entries = [
        user("before"),
        system("compact_boundary", content="Conversation compacted",
               compactMetadata={"trigger": "manual", "preTokens": 91770, "postTokens": 23581}),
        user("This session is being continued...", isCompactSummary=True),
        user(cmd), user("<local-command-stdout>Compacted</local-command-stdout>"),
        user("after"),
    ]
    assert shown(blocks_of(entries)) == [("you", "before"), ("compacted", "compacted · manual · 92k → 24k tokens"),
                                         ("you", "after")]
    old = [user("summary only", isCompactSummary=True), user("after")]
    assert shown(blocks_of(old)) == [("compacted", "compacted"), ("you", "after")]


def test_commands_show_as_typed():
    cmd = "<command-name>/bridge:bridge-inbox</command-name>\n<command-message>x</command-message>\n<command-args>now</command-args>"
    assert shown(blocks_of([user(cmd), user("<bash-input>git status &amp;&amp; ls</bash-input>")])) == [
        ("you", "/bridge:bridge-inbox now"), ("you", "! git status && ls")]


def test_prompt_given_as_text_parts():
    assert shown(blocks_of([user([text("look"), {"type": "image", "source": {}}])])) == [("you", "look")]


def test_text_is_made_safe_to_draw():
    assert clean("a\x1b[31mred\x1b[0m\tb\x07\r\nc\x1b]0;title\x07") == "ared    b\nc"
    assert shown(blocks_of([user("paste \x1b[2Jof a screen"), assistant(text("ok\x1b[H"))])) == [
        ("you", "paste of a screen"), ("claude", "ok")]


def test_odd_entries_do_not_raise():
    entries = [{"type": "user"}, {"type": "user", "message": None}, {"type": "assistant", "message": {"content": "str"}},
               assistant("not a dict", {"type": "tool_use"}, {"type": "text"}), {"type": "system"},
               system("compact_boundary", compactMetadata="?"), system("turn_duration", durationMs="?"),
               user(["x", {"type": "text"}]), user("<task-notification></task-notification>")]
    assert [b.kind for b in blocks_of(entries)] == ["tools", "compacted"]


def test_read_entries_starts_at_a_whole_line_and_skips_bad_and_bulky_ones(tmp_path):
    f = tmp_path / "t.jsonl"
    bulk = '{"type":"api-request-blob","blob":"' + "x" * 300 + '"}\n'
    f.write_text(json.dumps(user("x" * 500)) + "\n" + "{broken\n" + bulk + json.dumps(user("last")) + "\n")
    assert [e["message"]["content"] for e in read_entries(f, max_bytes=100)] == ["last"]
    assert [e["type"] for e in read_entries(f)] == ["user", "user"]
    # A type that is not first on its line is still read: skipping is only a shortcut.
    f.write_text('{"uuid":"u","type":"system","subtype":"turn_duration"}\n{"type":"system","subtype":"x"}\n')
    assert len(read_entries(f)) == 2
    assert read_entries(tmp_path / "missing") == []


def test_find_transcript_by_session_id(tmp_path):
    (tmp_path / "-w-a").mkdir()
    (tmp_path / "-w-a" / "sid-a.jsonl").write_text("")
    assert find_transcript(tmp_path, "sid-a") == tmp_path / "-w-a" / "sid-a.jsonl"
    assert find_transcript(tmp_path, "sid-b") is None
    assert find_transcript(tmp_path / "missing", "sid-a") is None
    assert find_transcript(tmp_path, "../x") is None  # a session id is never a path


def test_load_history_keeps_only_the_newest_blocks(tmp_path):
    (tmp_path / "-w").mkdir()
    f = tmp_path / "-w" / "sid.jsonl"
    f.write_text("".join(json.dumps(user(f"m{i}")) + "\n" for i in range(50)))
    assert shown(load_history(tmp_path, "sid", max_blocks=3)) == [("you", "m47"), ("you", "m48"), ("you", "m49")]
    assert load_history(tmp_path, "nope") == []


def test_highlights_keep_asks_bridge_and_how_each_piece_of_work_ended():
    from switcher.history import highlights
    blocks = [
        Block("you", "release it"), Block("claude", "Checking the pipeline first."), Block("tools", "ran 3 shell commands"),
        Block("claude", "Released 3.3.2."), Block("turn", "4m 2s"),
        Block("bridge_in", "merge MR 12", None, "coord", "ASK"), Block("tools", "ran 1 shell command"),
        Block("event", "background: wait · completed"), Block("event", "background: tests · exit 2", intent="fail"),
        Block("claude", "Looking at the failure."), Block("bridge_out", "merged", None, "coord", "DONE"),
        Block("claude", "Merged and told the coordinator."), Block("turn", "1m 0s"), Block("recap", "All done."),
        Block("compacted", "compacted"), Block("claude", "Still going"),
    ]
    assert sorted(highlights(blocks)) == [0, 3, 5, 8, 10, 11, 13, 14, 15]
