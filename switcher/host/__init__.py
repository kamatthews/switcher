"""Everything that differs between Linux, macOS and Windows. Nothing outside this package asks which system it is on.

`api.py` is the contract; `linux.py`, `macos.py` and `windows.py` each build one Host. Stdlib only, so a chord stays fast.
"""
import functools
import sys

from switcher.host.api import Host, Processes, Shell

__all__ = ["Host", "Processes", "Shell", "build", "current"]


def build(platform: str) -> Host:
    """The Host for a `sys.platform` value. Each system is named: an unknown one must not fall into another's code."""
    if platform == "linux":
        from switcher.host import linux
        return linux.host()
    if platform == "darwin":
        from switcher.host import macos
        return macos.host()
    if platform == "win32":
        from switcher.host import windows
        return windows.host()
    raise RuntimeError(f"the switcher does not run on {platform}")


@functools.cache
def current() -> Host:
    return build(sys.platform)
