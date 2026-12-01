"""install.sh, run against a throwaway HOME and a stub `uv`, so the real ~/.local, ~/.config and ~/.bashrc are never touched."""
from __future__ import annotations

import os

import pytest

pytest.importorskip("termios", reason="install.sh is the Linux install")

import pty  # noqa: E402
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
EMPTY = '{"agents": []}\n'
GHOSTTY_LINE = "keybind = ctrl+super+left=csi:1;8D"
SYSTEM_TOOLS = ("bash", "dirname", "mkdir", "cp", "ln", "grep", "cat", "readlink", "touch", "date", "rm", "python3")


def tool_dir(tmp_path: Path, with_uv: bool) -> Path:
    """A PATH holding only the basic tools install.sh needs, plus (optionally) a stub uv that logs its arguments."""
    d = tmp_path / "tools"
    d.mkdir(exist_ok=True)
    for t in SYSTEM_TOOLS:
        if not (d / t).exists():
            (d / t).symlink_to(shutil.which(t))
    if with_uv:
        (d / "uv").write_text('#!/bin/sh\necho "$@" >>"$UV_LOG"\n')
        (d / "uv").chmod(0o755)
    return d


def install(tmp_path: Path, *args: str, with_uv: bool = True, stdin=subprocess.DEVNULL,
            ghostty: str = "1") -> subprocess.CompletedProcess:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    # The stub uv installs nothing, so the setup step runs this checkout's code directly.
    env = {"HOME": str(home), "PATH": str(tool_dir(tmp_path, with_uv)), "UV_LOG": str(tmp_path / "uv.log"),
           "SWITCHER_SETUP_CMD": "python3 -m switcher", "PYTHONPATH": str(REPO),
           "SWITCHER_GHOSTTY": ghostty}  # whether Ghostty is installed, so the answer is not this machine's
    return subprocess.run([shutil.which("bash"), str(REPO / "install.sh"), *args], env=env, stdin=stdin,
                          capture_output=True, text=True)


def home(tmp_path: Path) -> Path:
    return tmp_path / "home"


def roster(tmp_path: Path) -> Path:
    return home(tmp_path) / ".config" / "blur-agents" / "roster.json"


def test_default_install_uses_uv_and_seeds_an_empty_roster(tmp_path):
    r = install(tmp_path)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "uv.log").read_text().strip() == f"tool install --editable {REPO}"
    assert roster(tmp_path).read_text() == EMPTY


def test_default_install_leaves_the_shell_and_tmux_alone(tmp_path):
    assert install(tmp_path).returncode == 0
    assert not (home(tmp_path) / ".bashrc").exists()
    assert not (home(tmp_path) / ".config" / "tmux").exists()
    assert not (home(tmp_path) / ".local" / "bin").exists()


def test_default_install_prints_the_ghostty_lines_and_the_status_snippet_but_edits_nothing(tmp_path):
    r = install(tmp_path)
    assert GHOSTTY_LINE in r.stdout and "keybind = ctrl+super+down=csi:1;8B" in r.stdout
    assert "blur-agents/status" in r.stdout
    assert not (home(tmp_path) / ".config" / "ghostty").exists()


def seed_file(tmp_path: Path) -> Path:
    seed = tmp_path / "seed.json"
    seed.write_text('{"agents": [{"name": "seeded", "dir": "~/git/seeded"}]}\n')
    return seed


def test_seed_roster_copies_the_given_file(tmp_path):
    seed = seed_file(tmp_path)
    assert install(tmp_path, "--seed-roster", str(seed)).returncode == 0
    assert roster(tmp_path).read_text() == seed.read_text()


def test_the_roster_is_never_overwritten(tmp_path):
    assert install(tmp_path).returncode == 0
    roster(tmp_path).write_text('{"agents": [{"name": "mine", "dir": "~/mine"}]}')
    assert install(tmp_path, "--seed-roster", str(seed_file(tmp_path))).returncode == 0
    assert "mine" in roster(tmp_path).read_text() and "seeded" not in roster(tmp_path).read_text()


def test_a_missing_seed_file_is_refused_before_anything_is_installed(tmp_path):
    r = install(tmp_path, "--seed-roster", str(tmp_path / "nope.json"))
    assert r.returncode == 1 and "nope.json" in r.stderr
    assert not (tmp_path / "uv.log").exists()


def test_a_second_default_install_is_harmless(tmp_path):
    assert install(tmp_path).returncode == 0
    assert install(tmp_path).returncode == 0
    assert roster(tmp_path).read_text() == EMPTY


def test_no_uv_exits_1_with_the_message(tmp_path):
    r = install(tmp_path, with_uv=False)
    assert r.returncode == 1
    assert "install uv first: https://docs.astral.sh/uv/" in r.stderr
    assert not roster(tmp_path).exists()


def test_install_script_is_valid_bash():
    subprocess.run(["bash", "-n", str(REPO / "install.sh")], check=True)


def install_on_a_terminal(tmp_path: Path, answers: str) -> str:
    """Runs install.sh with a real (pseudo) terminal on stdin, so it asks, and types the answers ahead of time."""
    master, slave = pty.openpty()
    try:
        os.write(master, answers.encode())
        r = install(tmp_path, stdin=slave)
    finally:
        os.close(master)
        os.close(slave)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_on_a_terminal_the_default_answer_is_no(tmp_path):
    statusline = home(tmp_path) / ".claude" / "statusline-command.sh"
    statusline.parent.mkdir(parents=True)
    statusline.write_text("#!/bin/bash\ninput=$(cat)\n")
    install_on_a_terminal(tmp_path, "\n\n\n")
    assert not (home(tmp_path) / ".config" / "ghostty" / "config").exists()
    assert not (home(tmp_path) / ".claude" / "rules" / "switcher-awake.md").exists()
    assert statusline.read_text() == "#!/bin/bash\ninput=$(cat)\n"


def test_on_a_terminal_yes_appends_the_keybinds_and_the_snippet_once(tmp_path):
    statusline = home(tmp_path) / ".claude" / "statusline-command.sh"
    statusline.parent.mkdir(parents=True)
    statusline.write_text("#!/bin/bash\ninput=$(cat)\n")
    install_on_a_terminal(tmp_path, "y\ny\ny\n")
    install_on_a_terminal(tmp_path, "y\ny\ny\n")  # the second run must see all three are already there
    assert (home(tmp_path) / ".claude" / "rules" / "switcher-awake.md").exists()
    ghostty = (home(tmp_path) / ".config" / "ghostty" / "config").read_text()
    assert ghostty.count(GHOSTTY_LINE) == 1 and ghostty.count("ctrl+super+up=csi:1;8A") == 1
    assert statusline.read_text().count("blur-agents/status") == 1
    subprocess.run(["bash", "-n", str(statusline)], check=True)


def test_the_status_snippet_writes_one_file_per_session(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path)}
    script = f'input=\'{{"session_id": "abc-1", "model": {{"display_name": "Opus"}}}}\'\n. "{REPO}/switcher/extras/statusline-snippet.sh"\n'
    subprocess.run(["bash", "-c", script], env=env, check=True)
    assert '"abc-1"' in (tmp_path / ".cache" / "blur-agents" / "status" / "abc-1.json").read_text()


def test_on_a_terminal_only_the_missing_ghostty_lines_are_appended(tmp_path):
    ghostty = home(tmp_path) / ".config" / "ghostty" / "config"
    ghostty.parent.mkdir(parents=True)
    ghostty.write_text(GHOSTTY_LINE + "\n")  # the first line was added by hand
    install_on_a_terminal(tmp_path, "y\nn\n")
    text = ghostty.read_text()
    for key in ("left=csi:1;8D", "right=csi:1;8C", "up=csi:1;8A", "down=csi:1;8B"):
        assert text.count(f"ctrl+super+{key}") == 1
    install_on_a_terminal(tmp_path, "y\nn\n")
    assert ghostty.read_text() == text


def test_without_ghostty_install_neither_prints_nor_offers_its_keybinds(tmp_path):
    master, slave = pty.openpty()
    try:
        os.write(master, b"y\ny\n")  # a yes to anything it asks
        r = install(tmp_path, stdin=slave, ghostty="0")
    finally:
        os.close(master)
        os.close(slave)
    assert r.returncode == 0, r.stderr
    assert "keybind =" not in r.stdout and "Ghostty" not in r.stdout
    assert not (home(tmp_path) / ".config" / "ghostty").exists()
    assert "ctrl+b" in r.stdout  # the fallback that needs no setup is still pointed out
