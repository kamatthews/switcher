"""POSIX sh: what Linux and macOS panes speak."""
import shlex
from typing import Mapping, Sequence


class Sh:
    def quote(self, text: str) -> str:
        return shlex.quote(text)

    def run(self, argv: Sequence[str]) -> str:
        return " ".join(shlex.quote(a) for a in argv)

    def with_args(self, line: str, args: Sequence[str]) -> str:
        return " ".join([line, *(shlex.quote(a) for a in args)])

    def or_else(self, first: str, second: str) -> str:
        return f"{first} || {second}"

    def with_env(self, env: Mapping[str, str], line: str) -> str:
        return " ".join([*(f"{k}={shlex.quote(v)}" for k, v in env.items()), line])

    def in_dir(self, folder: str, line: str) -> str:
        # Braces keep a line with its own || whole: sh reads `cd X && a || b` as `(cd X && a) || b`.
        return f"cd {shlex.quote(folder)} && {{ {line}; }}"

    def then_prompt(self, line: str) -> str:
        return f'{line}; exec "$SHELL"'

    def placeholder(self) -> str:
        # An ignored signal stays ignored across exec, so a stray ctrl-c in the slot does not close it.
        return "sh -c 'trap \"\" INT; printf \"Pick a session on the left.\\n\"; exec sleep 2147483647'"

    def argv(self, line: str) -> list[str]:
        return ["sh", "-c", line]
