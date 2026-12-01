"""The account and rate-limit lines under the key line. Standard library only, so `switcher ctl` can import it freely."""
import json
from dataclasses import dataclass
from pathlib import Path

_STALE_AFTER_S = 600.0


@dataclass(frozen=True)
class Window:
    used_pct: int
    resets_at: float  # epoch seconds


@dataclass(frozen=True)
class Usage:
    account: str | None  # "<emailAddress> · <organizationName>", or the email alone
    five_hour: Window | None
    seven_day: Window | None
    as_of: float | None  # mtime of the status file the windows came from


def read_account(claude_json: Path) -> str | None:
    """Only the email and organisation name are read: the rest of ~/.claude.json is private to Claude Code."""
    try:
        account = json.loads(claude_json.read_text(encoding="utf-8")).get("oauthAccount")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(account, dict):
        return None
    email, org = account.get("emailAddress"), account.get("organizationName")
    if not isinstance(email, str) or not email:
        return None
    return f"{email} · {org}" if isinstance(org, str) and org else email


def _window(raw: object) -> Window | None:
    if not isinstance(raw, dict):
        return None
    pct, resets = raw.get("used_percentage"), raw.get("resets_at")
    numeric = (int, float)
    if not isinstance(pct, numeric) or not isinstance(resets, numeric) or isinstance(pct, bool) or isinstance(resets, bool):
        return None
    return Window(round(pct), float(resets))


def _newest_rate_limits(status_dir: Path) -> tuple[dict, float] | None:
    """Every session writes its own status file, and a quiet one keeps old numbers, so only the newest counts."""
    found: list[tuple[float, dict]] = []
    try:
        files = list(status_dir.glob("*.json"))
    except OSError:
        return None
    for f in files:
        try:
            mtime = f.stat().st_mtime
            limits = json.loads(f.read_text(encoding="utf-8")).get("rate_limits")
        except (OSError, ValueError, AttributeError):
            continue  # a file caught mid-write, or not a status file at all
        if isinstance(limits, dict):
            found.append((mtime, limits))
    if not found:
        return None
    mtime, limits = max(found, key=lambda t: t[0])
    return limits, mtime


def read_usage(status_dir: Path, claude_json: Path) -> Usage:
    account = read_account(claude_json)
    newest = _newest_rate_limits(status_dir)
    if newest is None:
        return Usage(account, None, None, None)
    limits, mtime = newest
    return Usage(account, _window(limits.get("five_hour")), _window(limits.get("seven_day")), mtime)


def reset_in(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h{minutes % 60:02d}m"
    return f"{hours // 24}d{hours % 24:02d}h"


NO_DATA = "usage: no data yet"
WINDOW_GAP = "  "  # two spaces, so both windows with their ten-cell bars still fit a 48-column list


@dataclass(frozen=True)
class WindowParts:
    label: str  # "5h" or "7d"
    pct: int | None  # None when there is no number, or its window has already reset
    resets_in: str | None  # "4h40m"; None exactly when pct is None


@dataclass(frozen=True)
class UsageParts:
    account: str | None
    windows: tuple[WindowParts, ...] | None  # None when no window has data at all
    stale: str  # " (12m old)" once the numbers are over ten minutes old, else ""


def usage_parts(u: Usage, now: float) -> UsageParts:
    """The usage lines as their parts. The plain lines and the coloured ones on screen are both built from this, so
    their words cannot drift apart."""
    if u.five_hour is None and u.seven_day is None:
        return UsageParts(u.account, None, "")
    windows = []
    for label, w in (("5h", u.five_hour), ("7d", u.seven_day)):
        if w is None or w.resets_at <= now:  # a passed reset means the percentage is from the old window
            windows.append(WindowParts(label, None, None))
        else:
            windows.append(WindowParts(label, w.used_pct, reset_in(w.resets_at - now)))
    stale = ""
    if u.as_of is not None and now - u.as_of > _STALE_AFTER_S:
        stale = f" ({int((now - u.as_of) // 60)}m old)"
    return UsageParts(u.account, tuple(windows), stale)


def window_text(w: WindowParts) -> str:
    return f"{w.label} --" if w.pct is None else f"{w.label} {w.pct}% {w.resets_in}"


def usage_lines(u: Usage, now: float, width: int) -> list[str]:
    parts = usage_parts(u, now)
    out: list[str] = []
    if parts.account:
        out.append(parts.account)
    if parts.windows is None:
        out.append(NO_DATA)
    else:
        out.append(WINDOW_GAP.join(window_text(w) for w in parts.windows) + parts.stale)
    return [line[:width] for line in out]
