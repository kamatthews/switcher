"""`switcher setup`: the per-user part of installing, which works the same from a clone or from a wheel.

It seeds the roster and offers the three optional edits to the user's own config files. It asks only when someone is at a
terminal to answer, and the default answer is No.
"""
import shutil
import sys
from pathlib import Path
from typing import Callable, Iterable, Mapping, TextIO

from switcher import host
from switcher.host import Host

EXTRAS = Path(__file__).with_name("extras")
KEYBINDS = EXTRAS / "ghostty-keybinds.conf"
SNIPPET = EXTRAS / "statusline-snippet.sh"
AWAKE_RULE = EXTRAS / "awake-rule.md"
EMPTY_ROSTER = '{"agents": []}\n'

Ask = Callable[[str], bool]


def terminal_ask(prompt: str) -> bool:
    if not sys.stdin.isatty():
        return False
    try:
        answer = input(f"{prompt} [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower().startswith("y")


def seed_roster(roster: Path, seed: Path | None) -> None:
    # The switcher's add, remove and group keys rewrite the roster, so it is only ever seeded, never overwritten.
    if roster.exists():
        return
    roster.parent.mkdir(parents=True, exist_ok=True)
    if seed is None:
        roster.write_text(EMPTY_ROSTER, encoding="utf-8")
    else:
        shutil.copyfile(seed, roster)


def offer_keybinds(ghostty: Path, ask: Ask, out: TextIO) -> None:
    keybinds = [ln for ln in KEYBINDS.read_text(encoding="utf-8").splitlines() if ln.startswith("keybind")]
    print(f"\nGhostty keybinds for the ctrl+super chords (add to {ghostty}):", file=out)
    print("\n".join(keybinds), file=out)
    print("On GNOME, ctrl+super+d is also \"show desktop\"; free that one key (super+d still shows the desktop) with:\n"
          "  gsettings set org.gnome.desktop.wm.keybindings show-desktop \"['<Super>d', '<Primary><Alt>d']\"", file=out)
    have = set(ghostty.read_text(encoding="utf-8").splitlines()) if ghostty.exists() else set()
    # Only the lines that are not already there are offered, so a run after a partial hand edit adds the rest once.
    missing = [ln for ln in keybinds if ln not in have]
    if not missing:
        print("(already there)", file=out)
    elif ask(f"Append the missing ones to {ghostty}?"):
        ghostty.parent.mkdir(parents=True, exist_ok=True)
        with ghostty.open("a", encoding="utf-8") as f:
            f.write("\n# switcher chords\n" + "".join(f"{ln}\n" for ln in missing))
        print("appended", file=out)


GHOSTTY_APPS = (Path("/Applications/Ghostty.app"),)

def ghostty_in_use(home: Path, env: Mapping[str, str], which: Callable[[str], str | None] = shutil.which,
                   apps: Iterable[Path] | None = None) -> bool:
    """Whether to offer the Ghostty keybinds. SWITCHER_GHOSTTY=1/0 decides outright (the install tests use it, so the
    answer is not whatever the machine running them has)."""
    if env.get("SWITCHER_GHOSTTY") in ("0", "1"):
        return env["SWITCHER_GHOSTTY"] == "1"
    apps = (*GHOSTTY_APPS, home / "Applications" / "Ghostty.app") if apps is None else apps
    return which("ghostty") is not None or any(a.exists() for a in apps) or (home / ".config" / "ghostty").is_dir()


def offer_snippet(statusline: Path, ask: Ask, out: TextIO) -> None:
    snippet = SNIPPET.read_text(encoding="utf-8")
    print("\nOptional: for the model, context % and usage lines, paste this into your Claude Code status-line script:",
          file=out)
    print(snippet, end="", file=out)
    if statusline.exists() and "blur-agents/status" in statusline.read_text(encoding="utf-8"):
        print(f"(already in {statusline})", file=out)
    elif statusline.exists() and ask(f"Append it to {statusline}?"):
        with statusline.open("a", encoding="utf-8") as f:
            f.write("\n" + snippet)
        print("appended", file=out)


def offer_awake_rule(rules_dir: Path, ask: Ask, out: TextIO) -> None:
    target = rules_dir / "switcher-awake.md"
    print(f"\nOptional: a Claude Code rule that tells agents about `switcher awake`, so a long run is not put to sleep:",
          file=out)
    rule = AWAKE_RULE.read_text(encoding="utf-8")
    if target.exists() and target.read_text(encoding="utf-8") == rule:
        print("(already there)", file=out)
    elif ask(f"Copy it to {target}?"):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rule, encoding="utf-8")
        print("copied", file=out)


def setup(roster: Path, home: Path, seed: Path | None = None, ask: Ask = terminal_ask, out: TextIO | None = None,
          ghostty: bool | None = None, on: Host | None = None) -> None:
    out = out or sys.stdout  # looked up per call, so a redirected stdout is the one written to
    on = on or host.current()
    seed_roster(roster, seed)
    # The Ghostty keybinds are only offered to someone who has Ghostty; everyone else is told the keys their system has.
    if ghostty_in_use(home, {}) if ghostty is None else ghostty:
        offer_keybinds(home / ".config" / "ghostty" / "config", ask, out)
    else:
        on.key_advice(out)
    offer_snippet(home / ".claude" / "statusline-command.sh", ask, out)
    if "sleep" not in on.missing:  # where nothing sleeps there is nothing for the rule to tell agents
        offer_awake_rule(home / ".claude" / "rules", ask, out)
