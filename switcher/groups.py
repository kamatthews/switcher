"""Groups: the named sections of the list."""


def group_key(group: str) -> str:
    """Two spellings that differ only in case are the same group, so "dev" never makes a second section beside "DEV"."""
    return group.casefold()
