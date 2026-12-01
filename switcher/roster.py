"""The roster: which agents the switcher starts. Kept as a small JSON file the add/remove keys edit."""
import json
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Sequence

DEFAULT_PATH = Path("~/.config/blur-agents/roster.json").expanduser()
_PERMISSIONS = ("bypass", "normal")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_SESSION_ID = re.compile(r"[A-Za-z0-9-]+")


@dataclass(frozen=True)
class Entry:
    name: str  # also the /rename title, which is the identity bridge uses
    dir: str  # may start with ~
    permissions: str = "bypass"  # "bypass" = --dangerously-skip-permissions; "normal" = plain claude
    resume_by_name: bool = False  # True: `--resume <name>` instead of `--continue`, for a folder with several conversations
    session_id: str | None = None  # set when an outside session was adopted: `--resume <id>` reopens exactly that conversation
    group: str | None = None  # the list section this agent sits in; None means the "Other" section

    def __post_init__(self) -> None:
        # The name is typed into a shell, and a space would turn the rest of it into the prompt of a resumed conversation.
        if not _NAME.fullmatch(self.name):
            raise ValueError(f"name {self.name!r} must be letters, digits, '.', '_' or '-', starting with a letter or digit")
        if self.session_id is not None and not _SESSION_ID.fullmatch(self.session_id):
            raise ValueError(f"session_id {self.session_id!r} must be letters, digits and '-'")


class Roster:
    def __init__(self, entries: Sequence[Entry] = ()) -> None:
        self.entries: list[Entry] = list(entries)

    @classmethod
    def load(cls, path: Path) -> "Roster":
        try:
            text = Path(path).read_text(encoding="utf-8")
        except FileNotFoundError:
            return cls()
        data = json.loads(text)  # a corrupt roster must be loud: silently starting nothing would look like a working setup
        if not isinstance(data, dict) or not isinstance(data.get("agents"), list):
            raise ValueError(f"{path}: expected an object with an 'agents' list")
        entries = []
        for a in data["agents"]:
            if not isinstance(a, dict) or not isinstance(a.get("name"), str) or not isinstance(a.get("dir"), str):
                raise ValueError(f"{path}: every agent needs a string name and dir: {a!r}")
            sid = a.get("session_id")
            if sid is not None and not isinstance(sid, str):
                raise ValueError(f"{path}: session_id for {a['name']} must be a string")
            group = a.get("group")
            if group is not None and not isinstance(group, str):
                raise ValueError(f"{path}: group for {a['name']} must be a string")
            e = Entry(a["name"], a["dir"], a.get("permissions", "bypass"), bool(a.get("resume_by_name", False)), sid, group)
            if e.permissions not in _PERMISSIONS:
                raise ValueError(f"{path}: permissions for {e.name} must be one of {_PERMISSIONS}")
            entries.append(e)
        return cls(entries)

    def save(self, path: Path) -> None:
        def spell(e: Entry) -> dict:
            out: dict = {"name": e.name, "dir": e.dir}
            if e.permissions != "bypass":
                out["permissions"] = e.permissions
            if e.resume_by_name:
                out["resume_by_name"] = True
            if e.session_id:
                out["session_id"] = e.session_id
            if e.group:
                out["group"] = e.group
            return out

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")  # per process, so two writers never share a temp file
        tmp.write_text(json.dumps({"agents": [spell(e) for e in self.entries]}, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def add(self, e: Entry) -> None:
        if any(x.name == e.name for x in self.entries):
            raise ValueError(f"an agent named {e.name} is already in the roster")
        self.entries.append(e)

    def remove(self, name: str) -> Entry:
        for i, e in enumerate(self.entries):
            if e.name == name:
                return self.entries.pop(i)
        raise KeyError(name)

    def set_group(self, name: str, group: str | None) -> None:
        for i, e in enumerate(self.entries):
            if e.name == name:
                self.entries[i] = replace(e, group=group)
                return
        raise KeyError(name)
