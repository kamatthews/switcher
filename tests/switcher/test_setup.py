import io

from switcher import host
from switcher.setup import AWAKE_RULE, ghostty_in_use, offer_awake_rule, setup

NEVER = lambda prompt: False  # noqa: E731


def test_ghostty_counts_as_installed_from_its_config_folder_its_command_or_its_app(tmp_path):
    none = dict(which=lambda name: None, apps=())
    assert not ghostty_in_use(tmp_path, {}, **none)
    assert ghostty_in_use(tmp_path, {}, which=lambda name: "/usr/bin/ghostty", apps=())
    app = tmp_path / "Ghostty.app"
    app.mkdir()
    assert ghostty_in_use(tmp_path, {}, which=lambda name: None, apps=(app,))
    (tmp_path / ".config" / "ghostty").mkdir(parents=True)
    assert ghostty_in_use(tmp_path, {}, **none)


def test_switcher_ghostty_overrides_what_is_found(tmp_path):
    assert ghostty_in_use(tmp_path, {"SWITCHER_GHOSTTY": "1"}, which=lambda name: None, apps=())
    assert not ghostty_in_use(tmp_path, {"SWITCHER_GHOSTTY": "0"}, which=lambda name: "/usr/bin/ghostty", apps=())


def test_on_macos_without_ghostty_setup_explains_the_terminal_app_mappings(tmp_path):
    out = io.StringIO()
    setup(tmp_path / "roster.json", tmp_path, ask=NEVER, out=out, ghostty=False, on=host.build("darwin"))
    text = out.getvalue()
    assert "keybind =" not in text
    assert "Terminal" in text and all(seq in text for seq in (r"\033[1;6D", r"\033[1;6C", r"\033[1;6A", r"\033[1;6B"))
    assert "ctrl+b" in text


def test_on_linux_without_ghostty_setup_only_points_at_the_other_keys(tmp_path):
    out = io.StringIO()
    setup(tmp_path / "roster.json", tmp_path, ask=NEVER, out=out, ghostty=False, on=host.build("linux"))
    text = out.getvalue()
    assert "keybind =" not in text and "Terminal.app" not in text
    assert "ctrl+b" in text and "ctrl+shift" in text


def test_with_ghostty_setup_offers_its_keybinds_as_before(tmp_path):
    out = io.StringIO()
    setup(tmp_path / "roster.json", tmp_path, ask=NEVER, out=out, ghostty=True, on=host.build("darwin"))
    assert "keybind = ctrl+super+left" in out.getvalue()


def test_offer_awake_rule_copies_on_yes(tmp_path):
    rules, out, asked = tmp_path / ".claude" / "rules", io.StringIO(), []
    offer_awake_rule(rules, lambda prompt: asked.append(prompt) or True, out)
    assert (rules / "switcher-awake.md").read_text() == AWAKE_RULE.read_text()
    assert len(asked) == 1 and "switcher-awake.md" in asked[0]
    assert "switcher awake" in out.getvalue()


def test_offer_awake_rule_skips_when_present(tmp_path):
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "switcher-awake.md").write_text(AWAKE_RULE.read_text())
    out = io.StringIO()
    offer_awake_rule(rules, lambda prompt: (_ for _ in ()).throw(AssertionError("asked")), out)
    assert "(already there)" in out.getvalue()


def test_offer_awake_rule_default_no(tmp_path):
    offer_awake_rule(tmp_path / "rules", lambda prompt: False, io.StringIO())
    assert not (tmp_path / "rules").exists()


def test_awake_rule_is_short():
    text = AWAKE_RULE.read_text()
    assert "switcher awake 4h" in text and "switcher awake off" in text and len(text) < 1500


def test_on_windows_setup_names_the_chords_and_does_not_offer_the_awake_rule(tmp_path):
    out, asked = io.StringIO(), []
    setup(tmp_path / "roster.json", tmp_path, ask=lambda prompt: asked.append(prompt) or False, out=out, ghostty=False,
          on=host.build("win32"))
    text = out.getvalue()
    assert "ctrl+alt+shift+arrows" in text and "keybind =" not in text
    assert "switcher awake" not in text and not any("switcher-awake" in a for a in asked)  # nothing sleeps there
