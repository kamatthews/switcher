"""The account and usage lines: the newest status file wins, and every failure reads as "no data", never an error."""
import json
import os

from helpers import NOW, make_paths

from switcher.state import default_paths
from switcher.usage import Usage, Window, read_account, read_usage, usage_lines


def status(paths, name, mtime, five=None, seven=None, rate_limits=True):
    body: dict = {"model": {"id": "m"}}
    if rate_limits:
        body["rate_limits"] = {}
        if five:
            body["rate_limits"]["five_hour"] = {"used_percentage": five[0], "resets_at": five[1]}
        if seven:
            body["rate_limits"]["seven_day"] = {"used_percentage": seven[0], "resets_at": seven[1]}
    f = paths.status_dir / f"{name}.json"
    f.write_text(json.dumps(body))
    os.utime(f, (mtime, mtime))


def claude_json(paths, **account):
    paths.claude_json.write_text(json.dumps({"oauthAccount": account, "other": {"secret": "x"}}))


def test_paths_default_and_state_dir(tmp_path):
    assert default_paths({"SWITCHER_STATE_DIR": str(tmp_path)}).claude_json == tmp_path / "claude.json"
    assert default_paths({}).claude_json.name == ".claude.json"


def test_the_newest_file_wins_even_when_an_older_one_has_higher_numbers(tmp_path):
    paths = make_paths(tmp_path)
    status(paths, "old", NOW - 500, five=(90, NOW + 100), seven=(95, NOW + 100))
    status(paths, "new", NOW - 10, five=(17, NOW + 4 * 3600 + 40 * 60), seven=(49, NOW + 2 * 86400 + 9 * 3600))
    u = read_usage(paths.status_dir, paths.claude_json)
    assert u.five_hour == Window(17, NOW + 4 * 3600 + 2400)
    assert u.seven_day is not None and u.seven_day.used_pct == 49
    assert u.as_of == NOW - 10


def test_files_without_rate_limits_and_corrupt_files_are_skipped(tmp_path):
    paths = make_paths(tmp_path)
    status(paths, "good", NOW - 900, five=(5, NOW + 60))
    status(paths, "bare", NOW - 100, rate_limits=False)
    (paths.status_dir / "corrupt.json").write_text("{not json")
    os.utime(paths.status_dir / "corrupt.json", (NOW - 5, NOW - 5))
    (paths.status_dir / "list.json").write_text("[1]")
    u = read_usage(paths.status_dir, paths.claude_json)
    assert u.five_hour is not None and u.five_hour.used_pct == 5
    assert u.as_of == NOW - 900


def test_no_status_dir_or_files_is_no_data(tmp_path):
    paths = make_paths(tmp_path)
    assert read_usage(tmp_path / "missing", paths.claude_json) == Usage(None, None, None, None)
    assert read_usage(paths.status_dir, paths.claude_json) == Usage(None, None, None, None)


def test_account_is_email_and_organization_or_the_email_alone(tmp_path):
    paths = make_paths(tmp_path)
    claude_json(paths, emailAddress="k@acme.org", organizationName="Acme")
    assert read_account(paths.claude_json) == "k@acme.org · Acme"
    claude_json(paths, emailAddress="k@acme.org")
    assert read_account(paths.claude_json) == "k@acme.org"


def test_missing_or_odd_claude_json_gives_no_account(tmp_path):
    paths = make_paths(tmp_path)
    assert read_account(paths.claude_json) is None
    paths.claude_json.write_text("{nope")
    assert read_account(paths.claude_json) is None
    paths.claude_json.write_text(json.dumps({"oauthAccount": {"organizationName": "Acme"}}))
    assert read_account(paths.claude_json) is None
    paths.claude_json.write_text(json.dumps({"oauthAccount": "x"}))
    assert read_account(paths.claude_json) is None


def test_read_usage_carries_the_account(tmp_path):
    paths = make_paths(tmp_path)
    claude_json(paths, emailAddress="k@acme.org", organizationName="Acme")
    assert read_usage(paths.status_dir, paths.claude_json).account == "k@acme.org · Acme"


def lines(five=None, seven=None, account=None, as_of=NOW, width=80):
    return usage_lines(Usage(account, five, seven, as_of), NOW, width)


def test_reset_formats():
    assert lines(Window(1, NOW + 40 * 60))[0] == "5h 1% 40m  7d --"
    assert lines(Window(17, NOW + 4 * 3600 + 40 * 60), Window(49, NOW + 2 * 86400 + 9 * 3600))[0] == \
        "5h 17% 4h40m  7d 49% 2d09h"
    assert lines(None, Window(3, NOW + 3600))[0] == "5h --  7d 3% 1h00m"


def test_an_expired_window_shows_dashes():
    assert lines(Window(99, NOW - 1), Window(49, NOW + 86400))[0] == "5h --  7d 49% 1d00h"


def test_the_stale_marker_appears_only_after_600_seconds():
    five = Window(17, NOW + 3600)
    assert "old" not in lines(five, as_of=NOW - 600)[0]
    assert lines(five, as_of=NOW - 12 * 60)[0].endswith(" (12m old)")


def test_no_data_yet():
    assert lines() == ["usage: no data yet"]
    assert lines(account="k@acme.org") == ["k@acme.org", "usage: no data yet"]


def test_the_account_line_comes_first():
    assert lines(Window(1, NOW + 60), account="k@acme.org · Acme")[0] == "k@acme.org · Acme"


def test_every_line_fits_the_width():
    out = lines(Window(17, NOW + 4 * 3600), Window(49, NOW + 86400), account="someone@example.com · A Long Organisation",
                as_of=NOW - 7200, width=12)
    assert out and all(len(line) <= 12 for line in out)
