from switcher.labels import age_label, ctx_label, model_label


def test_model_label_uses_the_model_id_family_and_version():
    assert model_label("claude-sonnet-5-5") == "S-5.5"
    assert model_label("claude-opus-5-5") == "O-5.5"
    assert model_label("claude-haiku-5-5") == "H-5.5"
    assert model_label("claude-fable-5-1") == "F-5.1"


def test_model_label_ignores_the_1m_context_suffix():
    assert model_label("claude-opus-5-5[1m]") == "O-5.5"


def test_model_label_is_a_question_mark_for_missing_or_unknown_ids():
    assert model_label(None) == "?"
    assert model_label("gpt-4") == "?"
    assert model_label("") == "?"


def test_ctx_label_rounds_down_to_whole_percent_and_marks_missing():
    assert ctx_label(32.4) == "32%"
    assert ctx_label(0) == "0%"
    assert ctx_label(None) == "--"


def test_age_label_buckets():
    cases = [(-5, "<1m"), (0, "<1m"), (125, "2m"), (41 * 60, "41m"), (3599, "59m"), (3600, "1h"), (7200, "2h"), (90000, "1d")]
    assert [age_label(s) for s, _ in cases] == [want for _, want in cases]
