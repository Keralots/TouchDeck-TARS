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


def test_emotion_tag_is_scoped_to_speech_not_to_every_reply():
    """Measured, not stylistic: "begin every reply with a tag" told the model to
    start with text, and once it started with text it never emitted a tool call.
    Tool accuracy went 1/4 -> 4/4 on the wording below, with the tag still
    present on every conversational turn. Do not put "every reply" back.
    """
    prompt = Persona().system_prompt()
    assert "Begin every reply with exactly one emotion tag" not in prompt
    assert "When you speak, your spoken words begin with exactly one emotion tag" in prompt
    assert "A tool call is not speech and carries no tag" in prompt


def test_house_clause_appears_only_when_there_is_a_house():
    assert "You control part of a real house" not in Persona().system_prompt()


def test_the_persona_is_told_what_it_controls():
    """Without a device list TARS answers "I have no access to that lamp" while
    the router is switching the lamp on. Measured, on real hardware."""
    with_house = Persona()
    with_house.house_devices = "- desk_lamp: The desk lamp in the office."
    prompt = with_house.system_prompt()
    assert "You control part of a real house" in prompt
    assert "desk_lamp: The desk lamp in the office." in prompt
    assert "Never claim you lack access to something on that list" in prompt


def test_brevity_survives_the_tool_fix():
    # The brevity clause is the character, not an obstacle: the tag wording
    # explained the whole 1/4 -> 4/4 jump, so this stayed untouched.
    prompt = Persona().system_prompt()
    assert "Two or three sentences is a long answer" in prompt


def test_classic_is_the_default_voice():
    prompt = Persona().system_prompt()
    assert "You may call him Cooper" in prompt
    assert "Answer what was asked, then stop." not in prompt


def test_calm_style_replaces_the_voice_and_quiets_humour():
    persona = Persona(humor=75)
    persona.set_style("calm")
    prompt = persona.system_prompt()
    assert "Answer what was asked, then stop." in prompt
    assert "Cooper" not in prompt
    assert "Humour setting: 20%" in prompt


def test_switching_back_restores_the_configured_dials():
    persona = Persona(humor=75, honesty=90)
    original = persona.system_prompt()
    persona.set_style("calm")
    persona.set_humor(40)
    persona.set_style("classic")
    assert persona.system_prompt() == original


def test_unknown_style_is_refused():
    import pytest

    with pytest.raises(ValueError):
        Persona().set_style("chatty")
    with pytest.raises(ValueError):
        Persona(style="chatty")
