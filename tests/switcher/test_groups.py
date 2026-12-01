from switcher.groups import group_key


def test_group_key_ignores_case():
    assert group_key("DEV") == group_key("dev") == "dev"
