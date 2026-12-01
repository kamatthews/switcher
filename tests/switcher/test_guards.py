"""Guards that keep the switcher running on three systems while CI runs on one.

They read the code as a syntax tree, so comments and docstrings never trip them. Each failure names the file and line
and says where the code belongs instead.
"""
import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "switcher"
HOST = PACKAGE / "host"

# The stand-in is a POSIX terminal program. It only runs where the host does not list "sleep" as missing.
POSIX_ONLY_MODULES = {PACKAGE / "standin.py"}

PLATFORM_ONLY_IMPORTS = {"shlex", "termios", "tty", "pty", "fcntl", "ctypes", "msvcrt", "winreg", "platform"}
PLATFORM_ONLY_TEXT = ("/proc/", "$SHELL", "$HOME", "sh -c", "||", "&&", "; exec", "2>/dev/null", "notify-send", "osascript",
                      "pbcopy", "powershell", "$env:")
PLATFORM_ONLY_WORDS = {"sh", "bash", "zsh", "powershell.exe"}  # a string that is exactly a shell's name
PLATFORM_ONLY_NAMES = {("sys", "platform"), ("os", "name"), ("socket", "AF_UNIX")}
WHERE = "it belongs in switcher/host/ (read switcher/host/api.py first)"


def _sources(root: Path):
    for path in sorted(root.rglob("*.py")):
        yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _docstrings(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                found.add(id(first.value))
    return found


def _platform_only(path: Path, tree: ast.AST) -> list[str]:
    out = []
    docstrings = _docstrings(tree)
    rel = path.relative_to(PACKAGE.parent)
    for node in ast.walk(tree):
        what = None
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if (node.value.id, node.attr) in {("sys", "platform"), ("os", "name")}:
                what = f"asks which system it is on ({node.value.id}.{node.attr})"
            elif node.attr == "AF_UNIX":
                what = "uses a Unix socket"
        elif isinstance(node, ast.Import):
            names = {a.name.split(".")[0] for a in node.names} & PLATFORM_ONLY_IMPORTS
            what = f"imports {', '.join(sorted(names))}" if names else None
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in PLATFORM_ONLY_IMPORTS:
            what = f"imports {node.module}"
        elif isinstance(node, ast.ImportFrom) and any((node.module, a.name) in PLATFORM_ONLY_NAMES for a in node.names):
            what = f"imports a platform fact from {node.module}"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            hit = next((t for t in PLATFORM_ONLY_TEXT if t in node.value), None)
            hit = hit or (node.value if node.value in PLATFORM_ONLY_WORDS else None)
            what = f"writes {hit!r}, which only one system understands" if hit else None
        if what:
            out.append(f"{rel}:{node.lineno}: {what}; {WHERE}")
    return out


def test_nothing_outside_the_host_layer_is_written_for_one_system():
    found = []
    for path, tree in _sources(PACKAGE):
        if HOST in path.parents or path in POSIX_ONLY_MODULES:
            continue
        found += _platform_only(path, tree)
    assert not found, "\n" + "\n".join(found)


def _has(call: ast.Call, name: str) -> bool:
    return any(k.arg == name for k in call.keywords)


def _is_true(call: ast.Call, name: str) -> bool:
    return any(k.arg == name and isinstance(k.value, ast.Constant) and k.value.value is True for k in call.keywords)


def _binary(call: ast.Call, position: int) -> bool:
    mode = next((k.value for k in call.keywords if k.arg == "mode"), None)
    if mode is None and len(call.args) > position:
        mode = call.args[position]
    return isinstance(mode, ast.Constant) and isinstance(mode.value, str) and "b" in mode.value


def _no_encoding(path: Path, tree: ast.AST) -> list[str]:
    out = []
    rel = path.relative_to(PACKAGE.parent)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
        what = None
        if name in ("read_text", "write_text") and not _has(node, "encoding"):
            what = f"{name}() without encoding="
        elif name == "open" and not _has(node, "encoding"):
            # open(path, mode) takes the mode second; path.open(mode) takes it first.
            if not _binary(node, 1 if isinstance(func, ast.Name) else 0):
                what = "open() of a text file without encoding="
        elif name in ("run", "Popen", "check_output", "check_call") and not _has(node, "encoding"):
            if _is_true(node, "text") or _is_true(node, "universal_newlines"):
                what = f"subprocess {name}(text=True) without encoding="
        if what:
            out.append(f'{rel}:{node.lineno}: {what}; add encoding="utf-8" (Windows defaults to cp1252)')
    return out


def test_every_text_read_write_and_program_call_names_its_encoding():
    found = []
    for path, tree in _sources(PACKAGE):
        found += _no_encoding(path, tree)
    assert not found, "\n" + "\n".join(found)


def test_the_guards_see_what_they_are_meant_to_see():
    # A guard that silently matches nothing protects nothing, so each rule is shown one offender.
    bad = ast.parse(
        'import os, sys, shlex\n'
        'def f(p):\n'
        '    """A docstring that mentions /proc/ and sys.platform is fine."""\n'
        '    if sys.platform == "darwin" or os.name == "nt":\n'
        '        return "x||y"\n'
        '    from sys import platform\n'
        '    run("sh", "-c", f"cd {p} && go")\n'
        '    p.read_text()\n'
        '    open(p)\n'
        '    open(p, "rb")\n'
        '    p.open("w")\n'
        '    subprocess.run(["x"], text=True)\n'
        '    subprocess.run(["x"], capture_output=True)\n'
    )
    here = PACKAGE / "example.py"
    # the shlex import, both checks, the || line, the from-import, "sh" and the && line; not the docstring
    assert len(_platform_only(here, bad)) == 7
    assert len(_no_encoding(here, bad)) == 4  # read_text, open(p), p.open("w"), run(text=True); not "rb", not bytes
