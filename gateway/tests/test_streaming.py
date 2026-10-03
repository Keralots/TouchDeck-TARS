from tars.audio import VoiceEffects, iter_frames
from tars.session import _drain_sentences, _first_chunk, is_dismissal, is_speech


def test_incomplete_sentence_is_held_back():
    assert _drain_sentences("The docking ring is") == ([], "The docking ring is")


def test_complete_sentence_is_released():
    out, rest = _drain_sentences("Docking in thirty seconds. Hold on")
    assert out == ["Docking in thirty seconds."]
    assert rest == "Hold on"


def test_short_fragments_merge_forward():
    # "No." alone is too short to be worth a round trip to TTS.
    out, _ = _drain_sentences("No. It is necessary. And")
    assert out == ["No. It is necessary."]


def test_nothing_is_lost_across_calls():
    stream = "Plenty of slaves for my robot colony. Cue laughter. Done"
    emitted, buffer = [], ""
    for char in stream:
        buffer += char
        sentences, buffer = _drain_sentences(buffer)
        emitted.extend(sentences)
    rebuilt = " ".join(emitted + [buffer]).split()
    assert rebuilt == stream.split()


def test_frames_are_padded_not_dropped():
    frames = list(iter_frames(b"\x01" * 100, 64))
    assert len(frames) == 2
    assert all(len(f) == 64 for f in frames)
    assert frames[1].endswith(b"\x00")


def test_effects_disabled_yields_no_filter():
    assert VoiceEffects(enabled=False).filter_chain(16000) is None


def test_pitch_shift_corrects_tempo():
    chain = VoiceEffects(pitch_scale=0.5).filter_chain(16000)
    assert "asetrate=8000" in chain
    assert "atempo=2.000000" in chain


def test_rate_is_normalised_before_pitch_shift():
    # asetrate reinterprets the incoming rate, so a source at some other rate
    # (Edge TTS delivers 24 kHz) must be resampled before it, not after.
    chain = VoiceEffects(pitch_scale=0.93).filter_chain(16000)
    stages = chain.split(",")
    assert stages[0] == "aresample=16000"
    assert stages[1].startswith("asetrate=")


def test_first_chunk_breaks_at_a_clause():
    head, rest = _first_chunk("Operational, fully charged, and overqualified for this")
    assert head == "Operational, fully charged,"
    assert rest.startswith("and overqualified")


def test_first_chunk_waits_for_enough_text():
    # Speaking two words costs a whole TTS round trip; it is not worth it.
    assert _first_chunk("Short") == ("", "Short")


def test_first_chunk_holds_an_unpunctuated_run():
    run = "no punctuation anywhere in this long run of words at all"
    assert _first_chunk(run) == ("", run)


def test_short_opening_sentence_falls_through_to_the_sentence_splitter():
    # Below the clause threshold, but a complete sentence the normal path emits.
    assert _first_chunk("Ninety percent. That leaves ten")[0] == ""
    assert _drain_sentences("Ninety percent. That leaves ten")[0] == ["Ninety percent."]


def test_punctuation_only_transcripts_are_not_speech():
    # Whisper answers silence with invented punctuation, which in realtime mode
    # arrives constantly and gets answered as if someone had spoken.
    for junk in (".", "..", " . ", "?", "!!!", "", "   ", "-"):
        assert is_speech(junk) is False


def test_stock_hallucinations_are_rejected():
    assert is_speech("Thank you.") is False
    assert is_speech("thanks for watching!") is False


def test_short_real_answers_survive():
    for real in ("Oh.", "No.", "Yes", "42", "Stop.", "TARS?"):
        assert is_speech(real) is True


# --------------------------------------------------- hallucinated tool markup


from tars.session import _speakable  # noqa: E402


def test_plain_speech_passes_through_untouched():
    text = "[neutral] Zapalam lampke na biurku."
    assert _speakable(text) == (text, False)


def test_tool_markup_is_cut_off_the_spoken_part():
    """Observed on real hardware: with the router deciding, the persona is sent
    no tool schema, and qwen emits the syntax as prose anyway. It reached the
    speech engine and TARS read XML aloud."""
    spoken, markup = _speakable(
        "Zapalam.<tool_call><function=set_switch><parameter=device>desk_lamp"
    )
    assert spoken == "Zapalam."
    assert markup is True


def test_every_marker_shape_is_caught():
    for opener in ("<tool_call>", "<function=x>", "<parameter=y>", "<|tool|>"):
        spoken, markup = _speakable("Gotowe." + opener)
        assert markup is True, opener
        assert spoken == "Gotowe.", opener


def test_a_reply_that_is_only_markup_speaks_nothing():
    spoken, markup = _speakable("<tool_call><function=set_switch>")
    assert spoken == ""
    assert markup is True


def test_ordinary_angle_brackets_are_not_markup():
    # TARS is allowed to say "less than" without being silenced.
    text = "Temperatura spadla ponizej 20 stopni."
    assert _speakable(text) == (text, False)


# ----------------------------------------------------- hallucinated stutters


from tars.session import is_speech  # noqa: E402


def test_the_stutter_from_the_board_is_rejected():
    """Transcribed from silence on real hardware, then answered as if the user
    had said it. Not in any phrase list -- Whisper generated it."""
    assert not is_speech(
        "I'm going to go ahead and get a little bit of a little bit of "
        "a little bit of a little bit."
    )


def test_other_shapes_of_the_same_stutter():
    for text in (
        "thank you thank you thank you thank you",
        "Zapal lampke. Zapal lampke. Zapal lampke.",
        "and then and then and then and then we go",
    ):
        assert not is_speech(text), text


def test_real_speech_survives():
    for text in (
        "Turn on the ceiling light.",
        "Zapal lampke na biurku i podnies rolety.",
        "No, no, no -- the other one.",
        "How much humour do you have left?",
        "It is still on. Can you turn it off again?",
        "Ile masz ustawiony poziom humoru, bo chyba za duzo.",
    ):
        assert is_speech(text), text


def test_the_old_guards_still_hold():
    assert not is_speech("")
    assert not is_speech("   ")
    assert not is_speech("...")
    assert not is_speech("Thank you.")


def test_that_s_all_tars_ends_the_conversation_however_whisper_spells_it():
    for said in (
        "That's all, TARS.",
        "That’s all, Tars!",
        "that's all tars",
        "Thats all, tarts.",
        "That is all, TARS.",
        "That's all for now, TARS.",
        "That's all.",
        "To wszystko, TARS.",
        "To wszystko. To wszystko.",
        "That's all. That's all, TARS.",
        "That's all cars.",
        "that's all stars",
    ):
        assert is_dismissal(said) is True, said


def test_a_sentence_that_merely_contains_it_is_not_a_goodbye():
    # Ending the chat on these would cut someone off mid-thought.
    for said in (
        "That's all I wanted to ask.",
        "Is that all, TARS?",
        "That's all very well, TARS, but turn the light off.",
        "Not that's all.",
        "To wszystko wiem.",
    ):
        assert is_dismissal(said) is False, said
