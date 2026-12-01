"""A sleeper's conversation, read back from the file Claude Code keeps it in, for the stand-in to scroll through.

A live Claude draws on the terminal's alternate screen, so tmux keeps no scrollback for it, and a capture of its pane
holds only the last screen. The conversation file holds everything, from before every compaction too. This module only
reads it into blocks; `transcript.py` draws them. Stdlib only, as the stand-in must start in a blink.
"""
import html
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator

MAX_BLOCKS = 3000
MAX_BYTES = 64 * 1024 * 1024  # a long session's file runs past 100 MB; its end holds the newest messages

INTENTS = ("ASK", "FYI", "DONE")


@dataclass(frozen=True)
class Block:
    """One thing worth showing. `kind` is one of: you, claude, tools, bridge_in, bridge_out, event, recap, turn,
    compacted. `who` and `intent` describe a bridge message; an event that failed has intent "fail". `calls` holds a
    tools block's calls as (title, detail), for the expanded view."""
    kind: str
    text: str
    ts: float | None = None
    who: str = ""
    intent: str = ""
    calls: tuple[tuple[str, str], ...] = ()


_COMMAND = re.compile(r"<command-name>(.*?)</command-name>", re.S)
_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)
_BASH_INPUT = re.compile(r"<bash-input>(.*?)</bash-input>", re.S)
_SUMMARY = re.compile(r"<summary>(.*?)</summary>", re.S)
_EVENT = re.compile(r"<event>(.*?)</event>", re.S)
_BRIDGE_IN = re.compile(r"📬\s*\S+\s+from\s+(\S+)\s+\((\w+)\):\s*(.*)", re.S)
_BACKGROUND = re.compile(r'Background command "(.*)" (completed|failed|was \w+)(?: \(exit code (\d+)\))?', re.S)
_MONITOR = re.compile(r'Monitor event: "(.*?)"', re.S)
_BRIDGE_OUT = re.compile(r'bridge"\s+(send|reply)\b')
_FLAG = {name: re.compile(rf'--{name}\s+"((?:[^"\\]|\\.)*)"') for name in ("to", "intent", "subject")}
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x80-\x9f]")
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
# Lines of these types are never shown and make up most of a long file, so they are dropped without being parsed.
# Anything else is parsed: if Claude Code changes its format, that costs speed here, never history.
_BULK = re.compile(rb'\{"type":"(?!user"|assistant"|system")')

# Claude's own words for a run of tool calls, as in "ran 2 shell commands, read 1 file".
_PHRASES = {"Bash": ("ran", "shell command"), "Read": ("read", "file"), "Grep": ("searched", "time"),
            "Glob": ("searched", "time"), "Agent": ("ran", "agent"), "Task": ("ran", "agent")}
_EDITS = ("Edit", "Write", "NotebookEdit")
_OTHER = ("used", "other tool")
_NAMED_EDITS = 3


def clean(text: str) -> str:
    """Text that is safe to draw: no escape sequences or control characters, and tabs as spaces."""
    return _CONTROL.sub("", _ANSI.sub("", text).replace("\t", "    ").replace("\r\n", "\n"))


def find_transcript(projects_dir: Path, session_id: str) -> Path | None:
    if not session_id or "/" in session_id or session_id.startswith("."):
        return None
    try:
        return next(Path(projects_dir).glob(f"*/{session_id}.jsonl"), None)
    except OSError:
        return None


def iter_entries(path: Path, max_bytes: int = MAX_BYTES) -> Iterator[dict]:
    """The file's entries from its last `max_bytes`, one at a time: a stand-in must not hold a whole file in memory."""
    try:
        with open(path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(size - max_bytes, 0))
            if size > max_bytes:
                f.readline()  # the read started mid-line; that line is not whole
            for line in f:
                if _BULK.match(line):
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    yield entry
    except OSError:
        return


def read_entries(path: Path, max_bytes: int = MAX_BYTES) -> list[dict]:
    return list(iter_entries(path, max_bytes))


def _epoch(stamp) -> float | None:
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _tokens(n) -> str:
    return f"{round(n / 1000)}k" if isinstance(n, (int, float)) and n >= 1000 else str(n)


def _duration(ms) -> str:
    s = int(ms // 1000) if isinstance(ms, (int, float)) else 0
    h, m, s = s // 3600, s % 3600 // 60, s % 60
    return f"{h}h {m}m" if h else f"{m}m {s}s" if m else f"{s}s"


def _short(name: str) -> str:
    """A bridge peer without its user prefix: everyone on this machine shares it."""
    return clean(name).rsplit("/", 1)[-1][:40]


def _subject(text: str, intent: str) -> str:
    text = " ".join(clean(html.unescape(text)).split())
    return text[len(intent) + 1:].lstrip() if text.upper().startswith(intent + ":") else text


def _notification(content: str, ts: float | None) -> Block | None:
    event = _EVENT.search(content)
    summary = _SUMMARY.search(content)
    said = html.unescape(event.group(1)).strip() if event else ""
    bridge = _BRIDGE_IN.match(said)
    if bridge and bridge.group(2) in INTENTS:
        return Block("bridge_in", _subject(bridge.group(3), bridge.group(2)), ts, _short(bridge.group(1)),
                     bridge.group(2))
    title = html.unescape(summary.group(1)).strip() if summary else ""
    background = _BACKGROUND.match(title)
    if background:
        what, how, code = background.groups()
        failed = how != "completed" or (code not in (None, "0"))
        ending = f"exit {code}" if failed and code else how
        return Block("event", f"background: {clean(what.splitlines()[0])} · {ending}", ts,
                     intent="fail" if failed else "")
    monitor = _MONITOR.match(title)
    if monitor:
        first = clean(said.splitlines()[0]) if said else ""
        return Block("event", f"{clean(monitor.group(1))}: {first}" if first else clean(monitor.group(1)), ts)
    return Block("event", clean(title.splitlines()[0]), ts) if title else None


def _typed(content, ts: float | None) -> Block | None:
    """What a user entry shows as, or None for the many that are the harness talking and not a person."""
    if isinstance(content, list):
        if any(isinstance(p, dict) and p.get("type") == "tool_result" for p in content):
            return None
        content = "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text")
    if not isinstance(content, str) or not content.strip():
        return None
    cmd = _COMMAND.search(content)
    if cmd:
        args = _ARGS.search(content)
        return Block("you", clean(" ".join(x for x in (cmd.group(1).strip(), args.group(1).strip() if args else "") if x)), ts)
    shell = _BASH_INPUT.search(content)
    if shell:
        return Block("you", "! " + clean(html.unescape(shell.group(1)).strip()), ts)
    stripped = content.strip()
    if stripped.startswith("<task-notification"):
        return _notification(content, ts)
    if stripped.startswith("<"):
        return None  # a reminder or a command's output that the harness added
    if stripped.startswith("[Request interrupted"):
        return Block("event", "interrupted", ts, intent="fail")
    return Block("you", clean(stripped), ts)


def _first_line(value, limit: int = 240) -> str:
    text = clean(str(value)).strip()
    line = text.splitlines()[0] if text else ""
    return line[:limit] + ("…" if len(line) > limit or "\n" in text else "")


def _call(name: str, args: dict) -> tuple[str, str]:
    if name == "Bash":
        return (_first_line(args.get("description") or "Bash", 120), "$ " + _first_line(args.get("command", "")))
    for key in ("file_path", "notebook_path", "pattern", "skill", "description", "query", "url", "prompt"):
        if args.get(key):
            return (name, _first_line(args[key]))
    pretty = " · ".join(p for p in name.split("__")[1:]) if name.startswith("mcp__") else name
    return (pretty, _first_line(next((v for v in args.values() if isinstance(v, str) and v), "")))


def _bridge_out(args: dict, ts: float | None) -> Block | None:
    cmd = args.get("command")
    if not isinstance(cmd, str) or not _BRIDGE_OUT.search(cmd):
        return None
    found = {name: rx.search(cmd) for name, rx in _FLAG.items()}
    intent = found["intent"].group(1) if found["intent"] else ""
    if intent not in INTENTS or not found["subject"]:
        return None  # not a message this can read; it stays an ordinary shell command
    subject = found["subject"].group(1).replace('\\"', '"')
    return Block("bridge_out", _subject(subject, intent), ts, _short(found["to"].group(1)) if found["to"] else "",
                 intent)


def _tools_block(calls: list[tuple[str, dict]], ts: float | None) -> Block:
    counts: dict[tuple[str, str], int] = {}
    edited: list[str] = []
    for name, args in calls:
        if name in _EDITS:
            base = os.path.basename(str(args.get("file_path") or args.get("notebook_path") or "")) or "a file"
            if base not in edited:
                edited.append(base)
            counts[("edited", "")] = 1
        else:
            key = _PHRASES.get(name, _OTHER)
            counts[key] = counts.get(key, 0) + 1
    parts = []
    for (verb, noun), k in counts.items():
        if verb == "edited":
            more = len(edited) - _NAMED_EDITS
            parts.append("edited " + ", ".join(edited[:_NAMED_EDITS]) + (f" +{more} more" if more > 0 else ""))
        else:
            parts.append(f"{verb} {k} {noun}{'' if k == 1 else 's'}")
    return Block("tools", ", ".join(parts), ts, calls=tuple(_call(name, args) for name, args in calls))


def blocks_of(entries: Iterable[dict]) -> list[Block]:
    out: list[Block] = []
    calls: list[tuple[str, dict]] = []
    calls_ts: list[float | None] = [None]

    def flush() -> None:
        if calls:
            out.append(_tools_block(calls, calls_ts[0]))
            calls.clear()

    def add(block: Block) -> None:
        flush()
        out.append(block)

    for e in entries:
        kind = e.get("type")
        if e.get("isSidechain") or kind not in ("user", "assistant", "system"):
            continue
        ts = _epoch(e.get("timestamp"))
        compacted = bool(out) and out[-1].kind == "compacted"
        if kind == "system":
            sub = e.get("subtype")
            if sub == "compact_boundary":
                meta = e.get("compactMetadata")
                meta = meta if isinstance(meta, dict) else {}
                how = [str(meta["trigger"])] if meta.get("trigger") else []
                if meta.get("preTokens") and meta.get("postTokens"):
                    how.append(f"{_tokens(meta['preTokens'])} → {_tokens(meta['postTokens'])} tokens")
                add(Block("compacted", " · ".join(["compacted", *how]), ts))
            elif sub == "turn_duration" and isinstance(e.get("durationMs"), (int, float)) and e["durationMs"] > 0:
                add(Block("turn", _duration(e["durationMs"]), ts))
            elif sub == "away_summary" and isinstance(e.get("content"), str):
                add(Block("recap", clean(e["content"].replace("(disable recaps in /config)", "").strip()), ts))
            continue
        if e.get("isMeta"):
            continue
        msg = e.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if e.get("isCompactSummary"):
            if not compacted:  # an older file has the summary without a boundary entry before it
                add(Block("compacted", "compacted", ts))
        elif kind == "user":
            block = _typed(content, ts)
            # Claude records /compact just after the compaction it asked for; the marker already says it.
            if block is not None and not (compacted and block.kind == "you" and block.text.startswith("/compact")):
                add(block)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "tool_use":
                    args = part.get("input")
                    args = args if isinstance(args, dict) else {}
                    sent = _bridge_out(args, ts) if part.get("name") == "Bash" else None
                    if sent is not None:
                        add(sent)
                        continue
                    if not calls:
                        calls_ts[0] = ts
                    calls.append((str(part.get("name", "")), args))
                elif part.get("type") == "text" and str(part.get("text", "")).strip():
                    add(Block("claude", clean(str(part["text"])).strip(), ts))
    flush()
    return out


def load_history(projects_dir: Path, session_id: str, max_blocks: int = MAX_BLOCKS) -> list[Block]:
    path = find_transcript(projects_dir, session_id)
    return blocks_of(iter_entries(path))[-max_blocks:] if path else []


_KEPT = ("you", "bridge_in", "bridge_out", "compacted", "recap")
_ENDS_WORK = ("turn", "you", "bridge_in", "compacted")


def highlights(blocks: list[Block]) -> set[int]:
    """The blocks a summary keeps: what was asked, what went over bridge, and how each piece of work ended.

    How it ended is the last thing Claude said before the turn finished or something new came in; what it said on the
    way there is left out, with the tool calls.
    """
    keep: set[int] = set()
    last_reply = -1
    for n, b in enumerate(blocks):
        if b.kind in _ENDS_WORK and last_reply >= 0:
            keep.add(last_reply)
            last_reply = -1
        if b.kind in _KEPT or (b.kind == "event" and b.intent == "fail"):
            keep.add(n)
        elif b.kind == "claude":
            last_reply = n
    if last_reply >= 0:
        keep.add(last_reply)
    return keep
