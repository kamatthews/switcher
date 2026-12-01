"""`switcher asleep NAME`: what a sleeping agent's pane runs. Its last screen, frozen, and a prompt that wakes it.

It never types into anything: on Enter or Esc it replaces itself with the agent's Claude, which gets the typed text as
its first prompt. Stdlib only, so it starts in a blink and never loads Textual.
"""
import codecs
import os
import re
import select
import signal
import sys
import termios
import time
import tty
import unicodedata
from bisect import bisect_right
from typing import Callable, Mapping

from switcher import host
from switcher.history import Block, find_transcript, highlights, load_history
from switcher.sleep import SleepStore, marker_path, resume_command
from switcher.transcript import Laid, centred, clock, day_name, lay_out, pinned

_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|O[ -~]|[@-Z\\-_])")
_PARTIAL = re.compile(r"\x1b(?:\[[0-?]*[ -/]*|O)?$")  # an escape sequence whose last bytes have not arrived yet
_KEY_WAIT_S = 0.05
_VIOLET = "\x1b[38;2;200;182;255;48;2;43;36;64m"
_RESET = "\x1b[0m"
_CLAIM_WAIT_S = 10.0
_PASTE_START, _PASTE_END = "\x1b[200~", "\x1b[201~"
_MODES_ON = b"\x1b[?1049h\x1b[?1000h\x1b[?1006h\x1b[?2004h"
_MODES_OFF = b"\x1b[?2004l\x1b[?1006l\x1b[?1000l\x1b[?1049l"


def _width(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _cut(line: str, cols: int) -> str:
    """At most `cols` visible cells. Escapes are kept, as they cost no cells and carry the colours."""
    out, used, at = [], 0, 0
    while at < len(line):
        m = _ESCAPE.match(line, at)
        if m:
            out.append(m.group())
            at = m.end()
            continue
        w = _width(line[at])
        if used + w > cols:
            break
        out.append(line[at])
        used += w
        at += 1
    return "".join(out)


def _tail_fit(text: str, cols: int) -> str:
    """The end of `text` that fits, so the cursor end of what you are typing stays in view."""
    used, start = 0, len(text)
    while start > 0 and used + _width(text[start - 1]) <= cols:
        start -= 1
        used += _width(text[start])
    return text[start:]


_WHEEL = re.compile(r"\x1b\[<(\d+);\d+;\d+[Mm]")
_WHEEL_STEP = 3
_FOLD_KEY = "\x0f"  # ctrl+o, which is what expands a transcript in Claude Code
_SUMMARY_KEY = "\x13"  # ctrl+s
_SUMMARY_FOLD = 8  # lines of each outcome the summary shows before folding it
_VIOLET_TEXT = "\x1b[38;5;183m"
TOP, BOTTOM = 10**9, -(10**9)


def scroll_of(key: str, page: int) -> int:
    """How many lines a key or wheel moves the view up (negative: down). TOP and BOTTOM jump to either end."""
    if key in ("\x1b[H", "\x1b[1~", "\x1bOH"):
        return TOP
    if key in ("\x1b[F", "\x1b[4~", "\x1bOF"):
        return BOTTOM
    lines = page * (key.count("\x1b[5~") - key.count("\x1b[6~"))
    for m in _WHEEL.finditer(key):
        button = int(m.group(1))
        lines += _WHEEL_STEP if button == 64 else -_WHEEL_STEP if button == 65 else 0
    return lines


def jumps_of(key: str) -> int:
    """How many prompts the arrow keys in `key` move back (negative: forward)."""
    return key.count("\x1b[A") + key.count("\x1bOA") - key.count("\x1b[B") - key.count("\x1bOB")


def partial_escape(buf: str) -> bool:
    """True while `buf` ends part-way through an escape sequence. A lone Esc looks the same until nothing follows it."""
    return bool(_PARTIAL.search(buf))


class View:
    """What the pane shows: the conversation laid out for its width, the last screen under it, and where you are.

    The conversation is only read when you first scroll, so a stand-in that is never scrolled costs nothing: `up`
    starts every sleeper's stand-in at once, and they sleep to free memory.
    """

    def __init__(self, screen: str, load: Callable[[], list[Block]] | None = None) -> None:
        self.screen = screen
        self.offset = 0  # lines scrolled up from the bottom
        self.detail = False
        self.summary = False
        self.has_history = load is not None
        self._load = load
        self._blocks: list[Block] | None = None
        self._laid = Laid()
        self._content: list[str] = []
        self._key: tuple[int, bool, bool, bool] | None = None
        self._rows = 0  # the pane height the last layout was used at

    def _lay(self, cols: int) -> None:
        loaded = self._blocks is not None
        if self._key == (cols, self.detail, loaded, self.summary):
            return
        self._key = (cols, self.detail, loaded, self.summary)
        lines = self.screen.rstrip("\n").split("\n") if self.screen.strip() else []
        body = [_cut(ln.rstrip("\r"), cols) + _RESET for ln in lines]
        try:
            blocks = self._blocks or []
            only = highlights(blocks) if self.summary else None
            self._laid = lay_out(blocks, cols, self.detail, only, _SUMMARY_FOLD if self.summary else 0)
        except Exception:  # noqa: BLE001 (the conversation is a nicety; the wake prompt under it must always draw)
            self._laid = Laid()
        rule = [centred("last screen, as it was when it fell asleep", cols, _VIOLET_TEXT)] if self._laid.lines else []
        self._content = [*self._laid.lines, *rule, *body]

    def _open(self) -> None:
        if self._blocks is None:
            try:
                self._blocks = self._load() if self._load else []
            except Exception:  # noqa: BLE001 (a file Claude Code changed under us must never stop the stand-in waking it)
                self._blocks = []

    def _top(self, rows: int) -> int:
        return max(len(self._content) - self.offset - _keep(rows), 0)

    def _put_at_top(self, line: int, rows: int) -> None:
        self.offset = min(max(len(self._content) - _keep(rows) - line, 0), self._highest(rows))

    def _highest(self, rows: int) -> int:
        return max(len(self._content) - _keep(rows), 0)

    def _block_at(self, line: int) -> int:
        """The block drawn at `line`, or the next one below it, or -1 under the conversation."""
        owner = self._laid.owner
        while line < len(owner) and owner[line] < 0:
            line += 1
        return owner[line] if line < len(owner) else -1

    def _held(self, rows: int) -> tuple[int, int] | None:
        """The line at the top of the pane, as (its block, how far into the block), or None at the bottom."""
        top = self._top(rows)
        n = self._block_at(top) if self.offset else -1
        return (n, max(top - self._laid.owner.index(n), 0)) if n >= 0 else None

    def _ready(self, cols: int, rows: int, change: Callable[[], None] | None = None) -> None:
        """Lay out for this pane, after `change` if given. Only a layout that really changed moves anything, and then
        the line that was at the top is put back there: a plain scroll must move exactly as far as it was asked to."""
        held, was = self._held(self._rows or rows), self._key  # measured against the pane as it was last drawn
        if change:
            change()
        self._lay(cols)
        if self._key != was and held is not None:
            # In a summary the block that was at the top may not be drawn; the last one before it that is stands in.
            shown = max((n for n in set(self._laid.owner) if 0 <= n <= held[0]), default=-1)
            if shown >= 0:
                first = self._laid.owner.index(shown)
                into = held[1] if shown == held[0] else 0
                self._put_at_top(first + min(into, self._laid.owner.count(shown) - 1), rows)
        elif held is not None and self._rows and rows != self._rows:
            self._put_at_top(self._top(self._rows), rows)  # same layout, taller or shorter pane: same top line
        self._rows = rows
        self.offset = min(self.offset, self._highest(rows))

    def scroll(self, by: int, cols: int, rows: int) -> None:
        self._ready(cols, rows, self._open)
        self.offset = min(max(self.offset + by, 0), self._highest(rows))

    def jump(self, by: int, cols: int, rows: int) -> None:
        """Move `by` prompts back (negative: forward), putting that prompt at the top. Past the newest is the bottom."""
        self._ready(cols, rows, self._open)
        anchors = self._laid.anchors
        for _ in range(abs(by)):
            top = self._top(rows)
            before = self.offset
            if by > 0:
                at = bisect_right(anchors, top - 1) - 1
                if at >= 0:
                    self._put_at_top(anchors[at], rows)
                continue
            at = bisect_right(anchors, top)
            if at < len(anchors):
                self._put_at_top(anchors[at], rows)
            if at >= len(anchors) or self.offset == before:
                self.offset = 0  # nothing newer to stop at: back to the last screen

    def toggle_detail(self, cols: int, rows: int) -> None:
        def change() -> None:
            self._open()
            self.detail = not self.detail
        self._ready(cols, rows, change)

    def toggle_summary(self, cols: int, rows: int) -> None:
        def change() -> None:
            self._open()
            self.summary = not self.summary
        at_bottom = not self.offset
        self._ready(cols, rows, change)
        if at_bottom and self.summary:
            self.jump(1, cols, rows)  # from the last screen there is nothing of it in view yet: show its newest part

    def to_bottom(self) -> None:
        self.offset = 0

    def frame(self, since: float, typed: str, cols: int, rows: int) -> str:
        cols, rows = max(cols, 1), max(rows, 1)
        self._ready(cols, rows)
        keep = _keep(rows)
        self.offset = min(max(self.offset, 0), self._highest(rows))
        end = len(self._content) - self.offset
        top = max(end - keep, 0)
        body = self._content[top:end] if keep else []
        where = ""
        if self.offset and body and top < len(self._laid.lines):
            blocks = self._blocks or []
            anchors = self._laid.anchors
            at = bisect_right(anchors, top) - 1
            # The prompt these lines answer has scrolled off the top; one pinned line keeps saying which it was.
            if at >= 0 and self._laid.owner[top] != self._laid.owner[anchors[at]]:
                body = [pinned(blocks[self._laid.owner[anchors[at]]], cols), *body[1:]]
            timed = [n for n in dict.fromkeys(self._laid.owner[top:end]) if n >= 0 and blocks[n].ts is not None]
            # The time of what is on screen, or of the last timed thing above it.
            stamp = blocks[timed[0]].ts if timed else next(
                (blocks[n].ts for n in range(self._block_at(top), -1, -1) if blocks[n].ts is not None), None)
            where = f"{day_name(stamp, long=False)} {clock(stamp)}" if stamp is not None else ""
        at_time = time.strftime('%H:%M', time.localtime(since))
        # What matters most goes first: a narrow pane cuts the strip from the right.
        if self.offset:
            fold = "folds" if self.detail else "expands"
            mode = "SUMMARY · ^S full" if self.summary else "^S summary"
            strip = (f"☾ asleep since {at_time} · {where or f'{self.offset} lines up'} · {mode} · ↑↓ prompts"
                     f" · ^O {fold} tools · End returns · Enter wakes it")
        else:
            more = " · ↑ or wheel for history" if self.has_history else ""
            strip = f"☾ asleep since {at_time}{more} · Enter wakes it and sends this · Esc wakes it empty"
        shown = typed.replace("\r", "").replace("\n", "⏎").replace("\t", " ")
        box = "> " + _tail_fit(shown, max(cols - 2, 0))
        tail = ["", _VIOLET + _cut(strip, cols) + _RESET, _cut(box, cols)]
        return "\r\n".join([*body, *tail][-rows:])


def _keep(rows: int) -> int:
    """Rows left for the conversation above the gap, the strip and the box."""
    return max(rows - 4, 0)


def render(screen: str, since: float, typed: str, cols: int, rows: int, now: float) -> str:
    return View(screen).frame(since, typed, cols, rows)


def incomplete_paste(buf: str) -> bool:
    """A paste whose end marker has not arrived yet; the caller reads more before handling it."""
    start = buf.rfind(_PASTE_START)
    return start >= 0 and buf.find(_PASTE_END, start) < 0


def _pasted(text: str) -> str:
    # Inside a paste a newline is part of the message, not Enter; other control characters are dropped.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(ch for ch in text if ch in "\n\t" or ch.isprintable())


def handle_key(typed: str, key: str) -> tuple[str, str | None]:
    if key == "\x1b":
        return typed, "empty"
    at = 0
    while at < len(key):
        if key.startswith(_PASTE_START, at):
            end = key.find(_PASTE_END, at)
            body_end = end if end >= 0 else len(key)
            typed += _pasted(key[at + len(_PASTE_START):body_end])
            at = body_end + len(_PASTE_END) if end >= 0 else len(key)
            continue
        m = _ESCAPE.match(key, at)
        if m:  # an arrow or function key: no editing beyond typing and backspace here
            at = m.end()
            continue
        ch = key[at]
        at += 1
        if ch in ("\r", "\n"):
            return typed, "send" if typed else "empty"
        if ch in ("\x7f", "\x08"):
            typed = typed[:-1]
        elif ch.isprintable():
            typed += ch
    return typed, None


def _loader(paths, session_id: str) -> Callable[[], list[Block]] | None:
    """How to read this sleeper's conversation, or None if it has no file to read."""
    try:
        if find_transcript(paths.projects_dir, session_id) is None:
            return None
    except Exception:  # noqa: BLE001 (nothing about the conversation may stop the stand-in starting)
        return None
    return lambda: load_history(paths.projects_dir, session_id)


def _draw(fd: int, view: View, since: float, typed: str) -> None:
    size = os.get_terminal_size(fd)
    os.write(fd, ("\x1b[H\x1b[2J" + view.frame(since, typed, size.columns, size.lines)).encode())


def main(name: str, paths, env: Mapping[str, str] = os.environ) -> int:
    store = SleepStore(paths.sleep_dir, paths.bridge_sessions_dir)
    rec = store.read(name)
    if rec is None:
        print(f"{name} is not asleep", file=sys.stderr)
        return 1
    view = View(store.screen(name), _loader(paths, rec.session_id))
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    resized = [True]
    signal.signal(signal.SIGWINCH, lambda *_: resized.__setitem__(0, True))
    typed, action, buf = "", None, ""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")  # a character split across two reads survives
    tty.setraw(fd)
    # The alternate screen keeps redraws out of tmux's scrollback; SGR mouse reports bring the wheel here to scroll.
    # Bracketed paste makes a pasted newline text, not Enter.
    os.write(fd, _MODES_ON)
    try:
        while action is None:
            if resized[0]:
                resized[0] = False
                _draw(fd, view, rec.since, typed)
            ready, _, _ = select.select([fd], [], [], 0.5)
            if not ready:
                continue
            buf += decoder.decode(os.read(fd, 4096))
            # Esc wakes the agent, and an arrow key starts with Esc: wait a moment for the rest before deciding.
            while partial_escape(buf) and select.select([fd], [], [], _KEY_WAIT_S)[0]:
                buf += decoder.decode(os.read(fd, 4096))
            if incomplete_paste(buf):
                continue
            if partial_escape(buf) and buf != "\x1b":
                buf = buf[:buf.rindex("\x1b")]  # a sequence that never finished is not something typed
            size = os.get_terminal_size(fd)
            by, jumps = scroll_of(buf, max(size.lines - 5, 1)), jumps_of(buf)
            if by:
                view.scroll(by, size.columns, size.lines)
            elif jumps:
                view.jump(jumps, size.columns, size.lines)
            elif _FOLD_KEY in buf:
                view.toggle_detail(size.columns, size.lines)
            elif _SUMMARY_KEY in buf:
                view.toggle_summary(size.columns, size.lines)
            else:
                typed, action = handle_key(typed, buf)
                if typed:
                    view.to_bottom()  # typing shows the prompt it is going into
            buf = ""
            resized[0] = True
        claimed = store.claim(name)
        if claimed is None:
            # The list is waking it from a bridge ask and is about to replace this pane. Exiting first would close the
            # pane under it, so wait to be replaced instead.
            os.write(fd, b"\r\n waking...")
            time.sleep(_CLAIM_WAIT_S)
            return 0
        marker_path(store.bridge_sessions_dir, claimed.session_id).unlink(missing_ok=True)
        store.forget(name)
    finally:
        os.write(fd, _MODES_OFF)
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
    os.write(fd, b"\x1b[H\x1b[2J")
    argv = host.current().shell.argv(resume_command(claimed, typed if action == "send" else None))
    os.execvp(argv[0], argv)
    return 0  # not reached: exec replaced this process
