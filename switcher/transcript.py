"""Draws a sleeper's conversation the way Claude Code draws a live one, with a few things added for reading back.

The added things: a time on every prompt, a line where the day changes, bridge messages as their own coloured lines, and
the recaps and turn times Claude Code records but only shows once. Every line this returns fits the width it was asked
for, so the stand-in never has to cut one. Stdlib only.
"""
import re
import time
import unicodedata
from dataclasses import dataclass, field

from switcher.history import Block

MIN_COLS = 24  # narrower than this it lays out for 24 and cuts, which only a pane too small to read in ever sees
PROMPT_LINES = 12  # a pasted log does not push the rest of the conversation away; the expanded view shows it whole

BOLD, CODE, ITALIC = 1, 2, 4
_RESET = "\x1b[0m"
_WHITE, _GREY, _RULE, _BLUE, _VIOLET, _RED = (f"\x1b[38;5;{n}m" for n in (231, 246, 244, 153, 183, 174))
_BAR = "\x1b[48;5;237m"  # the band Claude Code puts behind a prompt
_INTENT = {"ASK": "\x1b[38;5;214m", "FYI": "\x1b[38;5;80m", "DONE": "\x1b[38;5;114m"}
_SGR = {BOLD: "\x1b[1m", CODE: _BLUE, ITALIC: "\x1b[3m"}

_INLINE = re.compile(r"(`+)(.+?)\1|\*\*(.+?)\*\*")
_TOKENS = re.compile(r"\s+|\S+")
_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADER = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_RULE_LINE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
_QUOTE = re.compile(r"^\s{0,3}>\s?(.*)$")
_ITEM = re.compile(r"^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")
_CELL_SPLIT = re.compile(r"(?<!\\)\|")

Spans = list[tuple[str, int]]


def cells(text: str) -> int:
    """How many terminal cells `text` takes: a wide character takes two, a combining mark none."""
    if text.isascii():
        return len(text)
    return sum(0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
               for ch in text)


def clip(text: str, width: int) -> str:
    """The start of `text` that fits in `width` cells."""
    if cells(text) <= width:
        return text
    used, out = 0, []
    for ch in text:
        w = cells(ch)
        if used + w > width:
            break
        out.append(ch)
        used += w
    return "".join(out)


def _chunks(word: str, width: int) -> list[str]:
    """A word too long for a line, in pieces that fit. Each piece holds at least one character, so it always ends."""
    out, piece, used = [], [], 0
    for ch in word:
        w = cells(ch)
        if piece and used + w > width:
            out.append("".join(piece))
            piece, used = [], 0
        piece.append(ch)
        used += w
    if piece:
        out.append("".join(piece))
    return out


def inline(text: str, style: int = 0) -> Spans:
    """`text` as styled spans: **bold** and `code`, the two marks that change how a reply reads."""
    if "`" not in text and "**" not in text:
        return [(text, style)]
    out: Spans = []
    at = 0
    for m in _INLINE.finditer(text):
        if m.start() > at:
            out.append((text[at:m.start()], style))
        if m.group(1):
            out.append((m.group(2), style | CODE))
        else:
            out.extend(inline(m.group(3), style | BOLD))
        at = m.end()
    if at < len(text):
        out.append((text[at:], style))
    return out


def wrap(spans: Spans, width: int, first: int | None = None) -> list[tuple[Spans, int]]:
    """Lines of at most `width` cells (`first` for the first line), each with the cells it uses. Breaks at spaces;
    a word longer than a line is broken where it must be."""
    width = max(width, 1)
    limit = max(first, 1) if first is not None else width
    lines: list[tuple[Spans, int]] = []
    line: Spans = []
    used = 0

    def end_line() -> None:
        nonlocal line, used, limit
        while line and line[-1][0].isspace():
            used -= cells(line.pop()[0])
        merged: Spans = []
        for text, style in line:  # one span per run of a style, so a line is painted with few colour codes
            if merged and merged[-1][1] == style:
                merged[-1] = (merged[-1][0] + text, style)
            else:
                merged.append((text, style))
        lines.append((merged, used))
        line, used, limit = [], 0, width

    for text, style in spans:
        for token in _TOKENS.findall(text):
            w = cells(token)
            if token.isspace():
                if line and used + w <= limit:
                    line.append((token, style))
                    used += w
                elif line:
                    end_line()
                continue
            if used + w <= limit:
                line.append((token, style))
                used += w
                continue
            if line:
                end_line()
            if w <= limit:
                line.append((token, style))
                used = w
                continue
            for piece in _chunks(token, limit):
                pw = cells(piece)
                if line and used + pw > limit:
                    end_line()
                line.append((piece, style))
                used += pw
    if line or not lines:
        end_line()
    return lines


def paint(spans: Spans, base: str = "") -> str:
    """The spans as text with colour codes. `base` is the colour around them, put back after each styled span."""
    out = [base]
    for text, style in spans:
        if style:
            out.append("".join(code for bit, code in _SGR.items() if style & bit) + text + _RESET + base)
        else:
            out.append(text)
    return "".join(out)


def _wrapped(text: str, width: int, base: str = "", style: int = 0, hang: str = "", lead: str = "") -> list[str]:
    """`text` wrapped and painted: `lead` starts the first line and `hang` every later one."""
    out = []
    rows = wrap(inline(text, style), width - cells(hang), first=width - cells(lead))
    for i, (spans, _) in enumerate(rows):
        out.append(base + (lead if i == 0 else hang) + paint(spans, base) + _RESET)
    return out


def _table(rows: list[list[str]], width: int) -> list[str]:
    ncol = max(len(r) for r in rows)
    grid = [[inline(c.strip()) for c in r] + [[("", 0)]] * (ncol - len(r)) for r in rows]
    natural = [max(max(cells("".join(t for t, _ in row[c])) for row in grid), 1) for c in range(ncol)]
    room = width - (3 * ncol + 1)
    if room < 3 * ncol:  # too many columns to draw as a grid here: one line a row, cells apart
        return [line for r in rows for line in _wrapped(" │ ".join(c.strip() for c in r), width, hang="  ")]
    widths = list(natural)
    while sum(widths) > room:  # take from the widest until it fits; narrow columns keep their words whole
        widths[widths.index(max(widths))] -= 1

    def border(left: str, mid: str, right: str) -> str:
        return left + mid.join("─" * (w + 2) for w in widths) + right

    out = [border("┌", "┬", "┐")]
    for r, row in enumerate(grid):
        laid = [wrap(row[c], widths[c]) for c in range(ncol)]
        for i in range(max(len(col) for col in laid)):
            parts = []
            for c in range(ncol):
                spans, used = laid[c][i] if i < len(laid[c]) else ([], 0)
                gap = widths[c] - used
                left = gap // 2 if r == 0 else 0  # Claude Code centres the header row
                parts.append(" " * (left + 1) + paint(spans) + " " * (gap - left + 1))
            out.append("│" + "│".join(parts) + "│")
        out.append(border("├", "┼", "┤") if r < len(grid) - 1 else border("└", "┴", "┘"))
    return out


def _table_rows(lines: list[str]) -> list[list[str]]:
    rows = []
    for ln in lines:
        body = ln.strip()
        body = body[1:] if body.startswith("|") else body
        body = body[:-1] if body.endswith("|") and not body.endswith("\\|") else body
        rows.append([c.replace("\\|", "|") for c in _CELL_SPLIT.split(body)])
    return rows


def markdown(text: str, width: int) -> list[str]:
    """A reply's text laid out for `width` cells: paragraphs, lists, headers, quotes, code and tables."""
    width = max(width, 1)
    src = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(src):
        ln = src[i]
        fence = _FENCE.match(ln)
        if fence:
            i += 1
            while i < len(src) and not src[i].lstrip().startswith(fence.group(1)):
                for piece in _chunks(src[i], max(width - 2, 1)) or [""]:
                    out.append(_BLUE + "  " + piece + _RESET)
                i += 1
            i += 1
            continue
        if ln.lstrip().startswith("|") and i + 1 < len(src) and "-" in src[i + 1] and _TABLE_SEP.match(src[i + 1]):
            j = i + 2
            while j < len(src) and src[j].lstrip().startswith("|"):
                j += 1
            out.extend(_table(_table_rows([ln, *src[i + 2:j]]), width))
            i = j
            continue
        i += 1
        if not ln.strip():
            out.append("")
            continue
        header = _HEADER.match(ln)
        if header:
            out.extend(_wrapped(header.group(1), width, style=BOLD))
            continue
        if _RULE_LINE.match(ln):
            out.append(_RULE + "─" * min(width, 40) + _RESET)
            continue
        quote = _QUOTE.match(ln)
        if quote:
            out.extend(_wrapped(quote.group(1), width, base=_GREY, lead="▎ ", hang="▎ "))
            continue
        item = _ITEM.match(ln)
        if item:
            lead = " " * min(len(item.group(1)), width // 3) + item.group(2) + " "
            out.extend(_wrapped(item.group(3), width, lead=lead, hang=" " * cells(lead)))
            continue
        indent, body = re.match(r"^(\s*)(.*)$", ln).groups()  # type: ignore[union-attr]  (matches any line)
        pad = " " * min(len(indent), width // 3)
        out.extend(_wrapped(body, width, lead=pad, hang=pad))
    return out


def clock(ts: float | None) -> str:
    return time.strftime("%I:%M %p", time.localtime(ts)).lstrip("0") if ts is not None else ""


def _day(ts: float) -> tuple[int, int, int]:
    tm = time.localtime(ts)
    return (tm.tm_year, tm.tm_mon, tm.tm_mday)


def day_name(ts: float, long: bool = True) -> str:
    tm = time.localtime(ts)
    return f"{time.strftime('%A' if long else '%a', tm)} {tm.tm_mday} {time.strftime('%b', tm)}"


def centred(label: str, cols: int, colour: str) -> str:
    """A rule across the pane with `label` in the middle."""
    label = clip(label, max(cols - 4, 0))
    side = cols - cells(label) - 2
    if side < 2:
        return colour + clip(label, cols) + _RESET
    return f"{_RULE}{'─' * (side // 2)} {colour}{label}{_RESET}{_RULE} {'─' * (side - side // 2)}{_RESET}"


def _prompt(b: Block, cols: int, detail: bool) -> list[str]:
    stamp = clock(b.ts)
    room = cols - 2
    first = room - cells(stamp) - 1 if stamp and room - cells(stamp) - 1 >= 8 else None
    rows: list[tuple[Spans, int]] = []
    for ln in b.text.split("\n"):
        rows.extend(wrap([(ln, 0)], room, first=first if not rows else None))
    hidden = 0 if detail or len(rows) <= PROMPT_LINES else len(rows) - PROMPT_LINES + 1
    if hidden:
        rows = rows[:PROMPT_LINES - 1]
    out = []
    for i, (spans, used) in enumerate(rows):
        gap = room - used
        tail = " " * gap
        if i == 0 and first is not None:
            tail = " " * (gap - cells(stamp)) + _GREY + stamp
        out.append(f"{_BAR}{_GREY}{'❯' if i == 0 else ' '} {_WHITE}{paint(spans, _WHITE)}{tail}{_RESET}")
    if hidden:
        note = clip(f"… {hidden} more lines · ctrl+o shows them", room)
        out.append(f"{_BAR}{_GREY}  {note}{' ' * (room - cells(note))}{_RESET}")
    return out


def _bridge(b: Block, cols: int) -> list[str]:
    colour = _INTENT.get(b.intent, _GREY)
    arrow, who = ("←", b.who or "bridge") if b.kind == "bridge_in" else ("→", b.who or "reply")
    lead = f"{arrow} {who} {b.intent} · "
    if cells(lead) > cols // 2:
        lead = f"{arrow} {b.intent} · "
    rows = wrap([(b.text, 0)], cols - 2, first=cols - cells(lead))
    weight = "\x1b[1m" if b.kind == "bridge_in" else ""  # what came in asks something of the agent; it stands out
    out = []
    for i, (spans, _) in enumerate(rows):
        start = f"{weight}{lead}\x1b[22m" if i == 0 else "  "
        out.append(colour + start + paint(spans, colour) + _RESET)
    return out


def _tools(b: Block, cols: int, detail: bool) -> list[str]:
    if not detail or not b.calls:
        return _wrapped(b.text, cols, base=_GREY, lead="  ", hang="  ")
    out = []
    for title, what in b.calls:
        out.append(_GREY + "● " + clip(title, cols - 2) + _RESET)
        if what:
            cut = clip(what, cols - 5)
            out.append(_GREY + "  ⎿  " + (cut if cut == what else clip(what, cols - 6) + "…") + _RESET)
    return out


def _block(b: Block, cols: int, detail: bool) -> list[str]:
    if b.kind == "you":
        return _prompt(b, cols, detail)
    if b.kind == "claude":
        body = markdown(b.text, cols - 2)
        return [(_WHITE + "● " + _RESET if i == 0 else "  ") + ln if ln else "" for i, ln in enumerate(body)]
    if b.kind == "tools":
        return _tools(b, cols, detail)
    if b.kind in ("bridge_in", "bridge_out"):
        return _bridge(b, cols)
    if b.kind == "event":
        mark, colour = ("✗ ", _RED) if b.intent == "fail" else ("▸ ", _GREY)
        return _wrapped(b.text, cols, base=colour, lead=mark, hang="  ")
    if b.kind == "recap":
        rows = wrap([("recap: ", BOLD), (b.text, ITALIC)], cols - 2)
        return [_GREY + ("※ " if i == 0 else "  ") + paint(spans, _GREY) + _RESET for i, (spans, _) in enumerate(rows)]
    if b.kind == "turn":
        stamp = clock(b.ts)
        return [_GREY + clip(f"✻ Worked for {b.text}" + (f" · {stamp}" if stamp else ""), cols) + _RESET]
    if b.kind == "compacted":
        stamp = clock(b.ts)
        return [centred(b.text + (f" · {stamp}" if stamp else ""), cols, _VIOLET)]
    return _plain(b, cols)


def _plain(b: Block, cols: int) -> list[str]:
    return [clip(piece, cols) for ln in b.text.split("\n") for piece in (_chunks(ln, cols) or [""])]


_RUN = ("bridge_in", "bridge_out", "event")  # these arrive in bursts; a burst reads as one group, with no gaps
ANCHORS = ("you", "bridge_in")  # what started a piece of work: where ↑ and ↓ stop, and what the pinned line shows


@dataclass
class Laid:
    lines: list[str] = field(default_factory=list)
    owner: list[int] = field(default_factory=list)  # for each line, the block it draws, or -1 for a gap or a day line
    anchors: list[int] = field(default_factory=list)  # the first line of each prompt and each bridge message that came in


def lay_out(blocks: list[Block], cols: int, detail: bool = False, only: set[int] | None = None,
            fold: int = 0) -> Laid:
    """Every block drawn for a pane `cols` wide. `detail` shows each tool call and whole prompts, as ctrl+o does.
    `only` draws just those blocks, and `fold` cuts a reply to that many lines: together they make the summary."""
    if cols < MIN_COLS:
        laid = lay_out(blocks, MIN_COLS, detail, only, fold)
        laid.lines = [_cut_painted(ln, max(cols, 1)) for ln in laid.lines]
        return laid
    laid = Laid()
    day = None
    before = None
    for n, b in enumerate(blocks):
        if only is not None and n not in only:
            continue
        try:
            drawn = _block(b, cols, detail)
            if fold and not detail and b.kind == "claude" and len(drawn) > fold:
                # Cut at the last gap that fits, so the fold never leaves half a table or half a paragraph.
                gaps = [i for i in range(1, fold - 1) if not drawn[i]]
                cut = gaps[-1] if gaps else fold - 1
                note = clip(f"… {len(drawn) - cut} more lines · ctrl+o shows them", cols - 2)
                drawn = [*drawn[:cut], f"{_GREY}  {note}{_RESET}"]
        except Exception:  # noqa: BLE001 (text nobody expected must cost that block its looks, never the wake prompt)
            drawn = _plain(b, cols)
        if not drawn:
            continue
        today = _day(b.ts) if b.ts is not None else day
        if today != day and b.ts is not None:
            if laid.lines:
                laid.lines.append("")
                laid.owner.append(-1)
            laid.lines.append(centred(day_name(b.ts), cols, _WHITE + "\x1b[1m"))
            laid.owner.append(-1)
            day, before = today, None
        if laid.lines and not (before in _RUN and b.kind in _RUN):
            laid.lines.append("")
            laid.owner.append(-1)
        if b.kind in ANCHORS:
            laid.anchors.append(len(laid.lines))
        laid.lines.extend(drawn)
        laid.owner.extend([n] * len(drawn))
        before = b.kind
    return laid


_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


def _cut_painted(line: str, cols: int) -> str:
    """`line`, colour codes and all, cut to `cols` cells."""
    out, used, at = [], 0, 0
    while at < len(line):
        m = _ESCAPE.match(line, at)
        if m:
            out.append(m.group())
            at = m.end()
            continue
        w = cells(line[at])
        if used + w > cols:
            break
        out.append(line[at])
        used += w
        at += 1
    return "".join(out) + _RESET


def pinned(b: Block, cols: int) -> str:
    """One line that says which prompt, or which bridge message, the lines below it belong to."""
    if cols < MIN_COLS:
        return _cut_painted(pinned(b, MIN_COLS), max(cols, 1))
    if b.kind == "you":
        stamp = clock(b.ts)
        room = cols - 2 - (cells(stamp) + 1 if stamp else 0)
        first = b.text.split("\n")[0]
        shown = clip(first, room)
        if shown != b.text:
            shown = clip(first, room - 1) + "…"
        gap = " " * (room - cells(shown))
        return f"{_BAR}{_GREY}❯ {_WHITE}{shown}{gap}{_GREY}{' ' + stamp if stamp else ''}{_RESET}"
    return _cut_painted(_bridge(b, 10_000)[0], cols) if b.kind in ("bridge_in", "bridge_out") else ""
