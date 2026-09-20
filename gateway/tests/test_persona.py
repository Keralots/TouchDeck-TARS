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
