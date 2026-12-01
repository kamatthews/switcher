"""How the list is drawn: colours, glyphs and column layout. Pure functions from plain data to Rich `Text`, so a look
can be tested without running the app. Nothing here decides what is shown; view.py and usage.py do that."""
import re
import textwrap
from dataclasses import dataclass
from typing import Callable

from rich.cells import cell_len
from rich.text import Text
from textual.theme import Theme

from switcher.labels import age_label
from switcher.ordering import Row
from switcher.usage import NO_DATA, WINDOW_GAP, Usage, WindowParts, usage_parts

METER_CELLS = 5
BAR_CELLS = 10
_FULL_NAME_MIN = 12  # below this much room for the name, the model and meter columns go so the name stays readable


@dataclass(frozen=True)
class Palette:
    text: str
    wait: str
    work: str
    review: str  # finished a turn you have not seen yet
    idle: str
    accent: str
    dim: str
    hint: str
    rule: str
    band: str  # the cursor row's background
    ok: str
    warn: str
    hot: str
    track: str  # the empty cells of a meter or bar
    match: str


# The v1 colours: waiting is xterm 214, idle xterm 244, the accent xterm 81. Review is xterm 141.
DARK = Palette(text="#d0d4dc", wait="bold #ffaf00", work="#5fd75f", review="#af87ff", idle="#808080", accent="#5fd7ff",
               dim="#6c7380", hint="italic #8a8f99", rule="#3a3f48", band="#253046", ok="#5fd75f", warn="#ffaf00", hot="#ff5f5f",
               track="#3a3f48", match="#0f1115 on #ffaf00")
LIGHT = Palette(text="#1d2129", wait="bold #a35a00", work="#1f7a2e", review="#7a3fc4", idle="#6b7078", accent="#006b8f",
                dim="#7a808a", hint="italic #7a808a", rule="#c9ccd2", band="#dce8f5", ok="#1f7a2e", warn="#a35a00", hot="#c0392b",
                track="#c9ccd2", match="#1d2129 on #ffd27a")

THEMES = [
    Theme("switcher-dark", primary=DARK.accent, accent=DARK.accent, foreground=DARK.text, background="#15171c",
          surface="#1a1d24", panel=DARK.band, warning=DARK.warn, error=DARK.hot, success=DARK.ok, dark=True),
    Theme("switcher-light", primary=LIGHT.accent, accent=LIGHT.accent, foreground=LIGHT.text, background="#fbfbfc",
          surface="#f1f2f4", panel=LIGHT.band, warning=LIGHT.warn, error=LIGHT.hot, success=LIGHT.ok, dark=False),
]


def palette(dark: bool) -> Palette:
    return DARK if dark else LIGHT


def level_style(pct: int, pal: Palette) -> str:
    return pal.hot if pct >= 80 else pal.warn if pct >= 50 else pal.ok


def _pct(text: str) -> int | None:
    m = re.fullmatch(r"\s*(\d+)%\s*", text)
    return int(m.group(1)) if m else None


def meter(pct: int | None, cells: int, pal: Palette) -> Text:
    filled = 0 if pct is None else max(0, min(cells, int(pct * cells / 100 + 0.5)))
    return Text.assemble(("▰" * filled, level_style(pct or 0, pal)), ("▱" * (cells - filled), pal.track))


def _fit(text: str, room: int) -> str:
    if cell_len(text) <= room:
        return text
    t = Text(text)
    t.truncate(room, overflow="ellipsis")
    return t.plain if room > 0 else ""


def agent_line(row: Row, width: int, show_meta: bool, model_w: int, query: str, pal: Palette) -> Text:
    """One agent: slot mark, state dot, name, age, then model, context meter and percentage while they fit."""
    state = row.state
    name_style = {"waiting": pal.wait, "review": "bold", "idle": pal.idle, "asleep": pal.idle}.get(state, "")
    dot_style = {"waiting": pal.wait, "working": pal.work, "review": pal.review}.get(state, pal.idle)
    meta_style = pal.idle if state in ("idle", "asleep") else pal.dim
    age_style = pal.wait if state == "waiting" else meta_style
    full_fixed = 3 + 5 + 2 + model_w + 1 + METER_CELLS + 4
    short_fixed = 3 + 5 + 4
    if show_meta and width - full_fixed >= _FULL_NAME_MIN:
        tier, fixed = "full", full_fixed
    elif show_meta:
        tier, fixed = "short", short_fixed
    else:
        tier, fixed = "bare", 3 + 5
    room = max(0, width - fixed)
    name = _fit(row.session.name, room)

    out = Text()
    out.append("▶" if row.in_slot else " ", style=pal.accent)
    out.append("☾" if state == "asleep" else "●", style=dot_style)
    out.append(" ")
    start = len(out)
    out.append(name + " " * (room - cell_len(name)), style=name_style)
    if query:
        at = name.casefold().find(query.casefold())
        if at >= 0:
            out.stylize(pal.match, start + at, start + at + len(query))
    out.append(f" {age_label(row.since):>4}", style=age_style)
    pct = _pct(row.ctx)
    if tier == "full":
        out.append(f"  {row.model:<{model_w}} ", style=meta_style)
        out.append_text(meter(pct, METER_CELLS, pal))
        out.append(f" {row.ctx:>3}", style=meta_style)
    elif tier == "short":
        out.append(f" {row.ctx:>3}", style=meta_style)
    out.truncate(width)  # under the fixed columns the line is cut, never wrapped
    return out


def header_line(label: str, count: str, arrow: str, is_open: bool, width: int, pal: Palette) -> Text:
    """A section divider: arrow, name, the count dimmed, then a thin rule filling the line. The count sits next to
    the name as `(3)`, not at the far end, so the words read the same as the plain header text."""
    # Built with append, not Text(..., style=): a style given to the constructor would colour the whole line.
    out = Text()
    out.append(arrow, style=pal.accent if is_open else pal.dim)
    out.append(f" {label} ")
    out.append(f"({count}) ", style=pal.dim)
    out.append("─" * max(0, width - cell_len(out.plain)), style=pal.rule)
    out.truncate(width)
    return out


def hint_line(text: str, width: int, pal: Palette) -> Text:
    return Text(_fit(f"   ↳ {text}", width), style=pal.hint)


def empty_lines(text: str, first_run: bool, width: int, height: int, pal: Palette) -> list[Text]:
    """The empty state, centred: the first sentence as a heading, the rest wrapped on whole words.
    Wrapping on spaces only keeps the message's words intact, so the lines joined with spaces read as the message."""
    head, _, rest = text.partition(". ")
    head = head if not rest else head + "."
    lines: list[Text] = [Text("◆", style=pal.accent), Text(""), Text(head, style="bold")]
    if rest:
        lines.append(Text(""))
        for chunk in textwrap.wrap(rest, max(10, min(36, width - 2))):
            t = Text(chunk, style=pal.dim)
            t.highlight_regex(r"(?<=Press )[A?](?= )", pal.accent + " bold")
            lines.append(t)
    if first_run:
        lines += [Text(""), Text("Press ? for every key.", style=pal.dim)]
        lines[-1].stylize(pal.accent + " bold", 6, 7)
    for t in lines:
        t.truncate(width)
        t.pad_left(max(0, (width - cell_len(t.plain)) // 2))
    top = max(0, (height - len(lines)) // 2)
    return [Text("") for _ in range(top)] + lines


def title_line(total: int, waiting: int, shown: int | None, width: int, pal: Palette, review: int = 0) -> Text:
    """`◆ switcher` and, on the right, how many agents, how many are waiting and how many are ready for review (or how
    many match the filter)."""
    left = Text("◆ switcher", style=pal.accent)
    if total == 0:
        options = [Text("no agents yet", style=pal.dim)]
    elif shown is not None:
        options = [Text(f"{shown} of {total} match", style=pal.dim), Text(f"{shown} match", style=pal.dim)]
    elif waiting or review:
        parts = [Text(f"{waiting} waiting", style=pal.wait)] if waiting else []
        parts += [Text(f"{review} to review", style=pal.review)] if review else []
        counts = Text(" · ", style=pal.dim).join(parts)
        options = [Text.assemble(Text(f"{total} agents · ", style=pal.dim), counts), counts, parts[0]]
    else:
        options = [Text(f"{total} agents", style=pal.dim)]
    for right in options:
        gap = width - cell_len(left.plain) - cell_len(right.plain)
        if gap >= 2:
            return Text.assemble(left, " " * gap, right)
    return left


def keys_line(footer: str, width: int, pal: Palette, keep: str = "/AD?") -> Text:
    """The key line, each key bright and its word dim. When it is too wide, keys drop one at a time from the right,
    those not in `keep` first, so the most used ones stay longest; `?` lists them all, so it is never dropped."""
    items = [i for i in footer.split("  ") if i]

    def drop(may_go: Callable[[str], bool]) -> None:
        while cell_len("  ".join(items)) > width:
            gone = next((i for i in reversed(items) if may_go(i.split(" ", 1)[0])), None)
            if gone is None:
                return
            items.remove(gone)

    drop(lambda key: key not in keep)
    drop(lambda key: key != "?")
    out = Text()
    for n, item in enumerate(items):
        key, _, word = item.partition(" ")
        if n:
            out.append("  ")
        out.append(key, style=pal.accent + " bold")
        out.append(f" {word}", style=pal.dim)
    out.truncate(width)
    return out


def _window(w: WindowParts, bars: bool, pal: Palette) -> Text:
    """One window, coloured. Without bars its words are exactly `usage.window_text`; the bars only add cells."""
    out = Text()
    out.append(f"{w.label} ", style=pal.dim)
    if w.pct is None:
        out.append("--", style=pal.dim)
        return out
    if bars:
        out.append_text(meter(w.pct, BAR_CELLS, pal))
        out.append(" ")
    out.append(f"{w.pct}%", style=level_style(w.pct, pal))
    out.append(f" {w.resets_in}", style=pal.dim)
    return out


def usage_text(u: Usage, now: float, width: int, pal: Palette) -> Text:
    """The account and rate-limit lines, coloured, with ten-cell bars while they fit. Built from the same parts as
    `usage_lines`, so the words on screen are the plain lines' words."""
    parts = usage_parts(u, now)
    lines: list[Text] = []
    if parts.account:
        lines.append(Text(parts.account, style=pal.dim))
    if parts.windows is None:
        lines.append(Text(NO_DATA, style=pal.dim))
    else:
        for bars in (True, False):
            line = Text(WINDOW_GAP).join(_window(w, bars, pal) for w in parts.windows)
            line.append(parts.stale, style=pal.dim)
            if cell_len(line.plain) <= width:
                break
        lines.append(line)
    for t in lines:
        t.truncate(width)
    return Text("\n").join(lines)


def keys_help(keys: str, pal: Palette, width: int = 80) -> Text:
    """The help text with the key column bright. Lines without a two-space gap are section headings and stay dim.
    When the two columns do not fit in `width`, each description goes on its own line under its key."""
    stacked = any(cell_len(line) > width for line in keys.splitlines())
    out: list[Text] = []
    for line in keys.splitlines():
        m = re.match(r"^(.*\S)(\s{2,})(.*)$", line)
        if not m:
            out.append(Text(line, style=pal.dim))
        elif stacked:
            out += [Text(m.group(1), style=pal.accent + " bold"), Text(f"  {m.group(3)}")]
        else:
            out.append(Text.assemble((m.group(1) + m.group(2), pal.accent + " bold"), m.group(3)))
    return Text("\n").join(out)
