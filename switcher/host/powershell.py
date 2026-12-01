"""Windows PowerShell 5.1: what the panes speak on Windows.

psmux runs every pane command through its default shell, which it takes from SHELL when its server starts. The
switcher starts its own server with SHELL set to PowerShell, so every pane command is written in PowerShell.
"""
import os
import sys
from typing import Mapping, Sequence

POWERSHELL = os.path.join(os.environ.get("SystemRoot", r"C:\WINDOWS"), "System32", "WindowsPowerShell", "v1.0",
                          "powershell.exe")


class PowerShell:
    def quote(self, text: str) -> str:
        # Single quotes: nothing inside is expanded, and a quote is written twice.
        return "'" + text.replace("'", "''") + "'"

    def run(self, argv: Sequence[str]) -> str:
        # No argument may contain a double quote: PowerShell 5.1 drops them on the way to a native program.
        return "& " + " ".join(self.quote(a) for a in argv)

    def with_args(self, line: str, args: Sequence[str]) -> str:
        return " ".join([line, *(self.quote(a) for a in args)])

    def or_else(self, first: str, second: str) -> str:
        # PowerShell 5.1 has no ||. $LASTEXITCODE is the exit code of the last native program.
        return f"{first}; if ($LASTEXITCODE) {{ {second} }}"

    def with_env(self, env: Mapping[str, str], line: str) -> str:
        return "; ".join([*(f"$env:{k} = {self.quote(v)}" for k, v in env.items()), line])

    def in_dir(self, folder: str, line: str) -> str:
        # $? is false when Set-Location failed. Only sleep uses this verb, so it has never run on Windows.
        return f"Set-Location -LiteralPath {self.quote(folder)}; if ($?) {{ {line} }}"

    def then_prompt(self, line: str) -> str:
        return line  # PowerShell stays at its prompt when the program exits; there is no shell to exec

    def placeholder(self) -> str:
        # There is no sh, so the switcher's own `placeholder` command does the same job.
        # -P keeps the current folder off the import path, so the pane runs this install and not a checkout it sits in.
        return self.run([sys.executable, "-P", "-m", "switcher", "placeholder"])

    def argv(self, line: str) -> list[str]:
        return [POWERSHELL, "-NoProfile", "-NoExit", "-Command", line]
