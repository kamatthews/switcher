"""Short text for one row of the list: model, context size and time."""
import re

# The id, not the display name, because the display name changes wording between releases. A 1M-context session
# reports its id with a "[1m]" suffix.
_MODEL_ID = re.compile(r"^claude-(sonnet|opus|haiku|fable)-(\d+)-(\d+)(?:-\d+)?(?:\[\w+\])?$")


def model_label(model_id: str | None) -> str:
    m = _MODEL_ID.match(model_id or "")
    if not m:
        return "?"
    family, major, minor = m.groups()
    return f"{family[0].upper()}-{major}.{minor}"


def ctx_label(pct: float | None) -> str:
    return "--" if pct is None else f"{int(pct)}%"


def age_label(seconds: float) -> str:
    if seconds < 60:
        return "<1m"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"
