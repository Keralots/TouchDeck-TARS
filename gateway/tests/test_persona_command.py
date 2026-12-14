from tars.persona import parse_persona_command


def test_style_switches_in_both_languages():
    for said, style in (
        ("TARS, calm mode.", "calm"),
        ("Switch to calm mode, TARS.", "calm"),
        ("Quiet mode please.", "calm"),
        ("Go back to classic mode.", "classic"),
        ("Normal mode.", "classic"),
        ("Set your style to classic.", None),  # word order not supported
        ("TARS, tryb spokojny.", "calm"),
        ("Przełącz się na tryb klasyczny.", "classic"),
        ("Włącz tryb cichy.", "calm"),
        ("Hey TARS, classic style.", "classic"),
        # Verbatim from the TouchDeck's ASR, 2026-11-18.
        ("There's calm mode.", "calm"),
        ("There's call mode.", "calm"),
        ("There's classic mode.", "classic"),
    ):
        result = parse_persona_command(said)
        if style is None:
            assert result is None, said
        else:
            assert result == {"style": style}, said


def test_humour_dial_by_voice():
    assert parse_persona_command("TARS, humor 30%.") == {"humor": 30}
    assert parse_persona_command("Set your humour setting to 60 percent.") == {"humor": 60}
    assert parse_persona_command("Ustaw poczucie humoru na 40 procent.") == {"humor": 40}
    assert parse_persona_command("Humor 150%") == {"humor": 100}


def test_questions_and_sentences_are_not_commands():
    for said in (
        "What is calm mode?",
        "Is calm mode on?",
        "I'd like you to stay calm.",
        "Turn the light to calm mode and dim it.",
        "Why is your humor so weird?",
        "Calm down.",
        "To jest tryb spokojny?",
    ):
        assert parse_persona_command(said) is None, said
