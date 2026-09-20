from tars.persona import Persona, split_emotion


def test_dials_appear_in_the_prompt():
    prompt = Persona(humor=75, honesty=90).system_prompt()
    assert "Humour setting: 75%" in prompt
    assert "Honesty setting: 90%" in prompt


def test_extreme_honesty_gets_its_own_clause():
    prompt = Persona(honesty=100).system_prompt()
    assert "not conducive to communication with emotional beings" in prompt


def test_dials_clamp_to_range():
    persona = Persona()
    assert persona.set_humor(140) == 100
    assert persona.set_honesty(-5) == 0


def test_emotion_tag_is_stripped():
    assert split_emotion("[confident] Docking in thirty seconds.") == (
        "confident",
        "Docking in thirty seconds.",
    )


def test_unknown_emotion_falls_back_but_keeps_text():
    mood, text = split_emotion("[smug] Obviously.")
    assert mood == "neutral"
    assert text == "Obviously."


def test_missing_tag_still_yields_speech():
    # A model that ignores the convention must not be silenced.
    assert split_emotion("Just words.") == ("neutral", "Just words.")


def test_auto_language_follows_the_speaker():
    prompt = Persona(language="auto").system_prompt()
    assert "whatever language the user just spoke" in prompt
    assert "Polish" in prompt


def test_pinned_language_does_not_invite_switching():
    prompt = Persona(language="en").system_prompt()
    assert "Reply in English, always." in prompt
    assert "whatever language" not in prompt


def test_polish_keeps_the_register():
    # Left to itself a model writes Polish like translated American ad copy.
    prompt = Persona(language="pl").system_prompt()
    assert "Reply in Polish" in prompt
    assert "not like a translated" in prompt


def test_language_labels_are_normalised():
    # Groq's verbose_json says "english"; faster-whisper says "en". The voice
    # map keys on ISO codes, and a mismatch silently picks the wrong voice.
    from tars.providers.base import Transcript, normalise_language

    assert normalise_language("English") == "en"
    assert normalise_language("polish") == "pl"
    assert normalise_language("en-US") == "en"
    assert normalise_language("pl_PL") == "pl"
    assert normalise_language("en") == "en"
    assert normalise_language("") is None
    assert normalise_language(None) is None
    assert Transcript("Cześć", "Polish").language == "pl"
