"""The running version, for `switcher --version`. Kept out of the package's __init__ so a chord never pays for it."""
import subprocess
from importlib import metadata
from pathlib import Path

UNKNOWN = "0.0.0+unknown"


def version() -> str:
    # A checkout first: an editable install's metadata is frozen at install time, while git knows about later commits.
    repo = Path(__file__).resolve().parent.parent
    if (repo / ".git").exists():
        try:
            r = subprocess.run(["git", "-C", str(repo), "describe", "--tags", "--dirty"], capture_output=True, text=True, encoding="utf-8",
                               timeout=5)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip().removeprefix("v")
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        return metadata.version("blur-switcher")
    except metadata.PackageNotFoundError:
        return UNKNOWN
