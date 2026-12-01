from switcher.screen import looks_waiting


def test_a_selector_or_trust_prompt_counts_as_waiting():
    assert looks_waiting("Enter to select · ↑/↓ to navigate · Esc to cancel")
    assert looks_waiting("Quick safety check: do you trust this folder?\n ❯ No, exit\n   Yes, I trust this folder")
    assert looks_waiting("Do you want to proceed?\n ❯ 1. Yes")


def test_an_ordinary_prompt_does_not():
    assert not looks_waiting("❯ \n  ⏵⏵ bypass permissions on · 1 monitor")
    assert not looks_waiting("")
