"""What the list shows, as plain data: sections, rows, hints. No colours and no Textual, so it tests without a screen."""
from dataclasses import dataclass
from pathlib import PurePath
from typing import AbstractSet, Mapping

from switcher.groups import group_key
from switcher.labels import age_label
from switcher.ordering import Row, Snapshot

EMPTY_TEXT = "No agents yet. Press A to add a running Claude session, or start one in a folder."
_OTHER = "OTHER"
_FIXED_COLUMNS = 20  # mark, dot, separators, the 4-wide time and the 10-wide model/context
_FIXED_COLUMNS_NO_META = 8  # the same without the two spaces and 10 columns of model/context


@dataclass(frozen=True)
class ViewRow:
    kind: str  # "header" | "agent" | "hint" | "empty"
    text: str = ""  # header label, hint text or empty-state message
    row: Row | None = None  # set on "agent" and "hint" rows
    group: str | None = None  # group key on a group header; None on the ACTIVE header
    collapsed: bool = False


def _matches(row: Row, group: str | None, needle: str) -> bool:
    # Plain substring on purpose: a query like "(" must not be read as a regex.
    folder = PurePath(row.session.cwd).name
    fields = (row.session.name, group or "", folder)
    return any(needle in f.casefold() for f in fields)


def build_view(
    snap: Snapshot,
    groups: Mapping[str, str | None],
    collapsed: AbstractSet[str],
    query: str = "",
    hints: Mapping[str, str] = {},
) -> list[ViewRow]:
    if not snap.active and not snap.roster:
        return [ViewRow("empty", EMPTY_TEXT)]
    needle = query.casefold()

    def keep(row: Row) -> bool:
        return not needle or _matches(row, groups.get(row.session.name), needle)

    def agent_rows(rows: list[Row]) -> list[ViewRow]:
        out: list[ViewRow] = []
        for r in rows:
            out.append(ViewRow("agent", row=r))
            hint = hints.get(r.session.name)
            if hint and r.state == "waiting":
                out.append(ViewRow("hint", hint, r))
        return out

    # The first spelling seen wins, and the order of `groups` is the order of the sections.
    labels: dict[str, str] = {}
    for g in groups.values():
        if g:
            labels.setdefault(group_key(g), g.upper())
    members: dict[str, list[Row]] = {k: [] for k in labels}
    other: list[Row] = []
    for r in snap.roster:
        if not keep(r):
            continue
        g = groups.get(r.session.name)
        (members[group_key(g)] if g else other).append(r)

    view: list[ViewRow] = []
    active = [r for r in snap.active if keep(r)]
    if active or not needle:
        view.append(ViewRow("header", f"ACTIVE ({len(active)})"))
        view += agent_rows(active)
    sections = [(k, labels[k], members[k]) for k in labels] + [(None, _OTHER, other)]
    for key, label, rows in sections:
        if not rows:
            continue
        # A filter reveals matches inside a collapsed group, or the search would look broken.
        is_collapsed = key is not None and key in collapsed and not needle
        view.append(ViewRow("header", f"{label} ({len(rows)})", group=key, collapsed=is_collapsed))
        if not is_collapsed:
            view += agent_rows(rows)
    if needle and not any(v.kind == "agent" for v in view):
        return [ViewRow("empty", f"No agents match “{query}”.")]
    return view


def selectable(view: list[ViewRow]) -> list[Row]:
    return [v.row for v in view if v.kind == "agent" and v.row is not None]


def row_text(row: Row, width: int, show_meta: bool) -> str:
    fixed = _FIXED_COLUMNS if show_meta else _FIXED_COLUMNS_NO_META
    room = max(0, width - fixed)
    title = row.session.name
    if len(title) > room:
        title = title[: room - 1] + "…" if room > 0 else ""
    body = f"{title:<{room}} {age_label(row.since):>4}"
    if show_meta:
        body += f"  {row.model + ' ' + row.ctx:>10}"
    # Below the fixed columns the line cannot fit, so it is cut rather than allowed to wrap.
    return f"{'▶' if row.in_slot else ' '}● {body}"[: max(0, width)]


def row_key(v: ViewRow) -> str | None:
    """What the cursor can rest on: an agent (by session id) or a group header, so a collapsed group can be reopened."""
    if v.kind == "agent" and v.row is not None:
        return v.row.session.session_id
    if v.kind == "header" and v.group is not None:
        return f"group:{v.group}"
    return None


def cursor_index(view: list[ViewRow], key: str | None, fallback: int) -> int:
    """Where the cursor is, or -1. The list reorders every tick, so it sticks to a key, not to a line."""
    stops = [i for i, v in enumerate(view) if row_key(v) is not None]
    if not stops:
        return -1
    for i in stops:
        if row_key(view[i]) == key:
            return i
    return min(stops, key=lambda i: (abs(i - fallback), i))


def step(view: list[ViewRow], key: str | None, delta: int) -> str | None:
    keys = [k for k in (row_key(v) for v in view) if k is not None]
    if not keys:
        return None
    if key not in keys:
        return keys[0]
    return keys[max(0, min(len(keys) - 1, keys.index(key) + delta))]


def next_agent(view: list[ViewRow], key: str | None, delta: int) -> str | None:
    """The agent `delta` rows on from `key`, wrapping at both ends. Headers are skipped: the down chord walks agents."""
    keys = [row_key(v) for v in view]
    agents = [i for i, v in enumerate(view) if v.kind == "agent" and v.row is not None]
    if not agents:
        return None
    at = keys.index(key) if key in keys else -1
    if at in agents:
        return keys[agents[(agents.index(at) + delta) % len(agents)]]
    # On a header (or nowhere): the first agent below it, or above it going up.
    ahead = [i for i in agents if i > at] if delta > 0 else [i for i in agents if i < at][::-1]
    return keys[(ahead or (agents if delta > 0 else agents[::-1]))[0]]


def after_leaving_active(view: list[ViewRow], key: str | None) -> str | None:
    """Where the cursor goes when the row at `key` leaves Active, or None to leave it on that row.

    The row it left behind, not the demoted one, so a triage can press D down the list without chasing each agent
    into its group: the next Active agent, else the one above it, else whatever followed Active.
    """
    keys = [row_key(v) for v in view]
    if key not in keys:
        return None
    at = keys.index(key)
    end = next((i for i in range(1, len(view)) if view[i].kind == "header"), len(view))
    if view[0].kind != "header" or view[0].group is not None or at >= end:
        return None  # not an Active row
    below = [k for k in keys[at + 1:end] if k is not None]
    above = [k for k in keys[1:at] if k is not None]
    after = [k for k in keys[end:] if k is not None]
    return next(iter(below or above[::-1] or after), None)


def window_start(total: int, height: int, at: int, top: int | None = None) -> int:
    """The first line to draw: `top` once the wheel has scrolled the list, else one that keeps line `at` near the
    middle once the list outgrows the pane. Either way the window never runs past an end of the list."""
    if height <= 0 or total <= height:
        return 0
    return max(0, min(at - height // 2 if top is None else top, total - height))
