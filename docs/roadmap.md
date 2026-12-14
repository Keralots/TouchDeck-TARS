# Roadmap

Ordering principle: prove the brain before printing 1.5 kg of PETG.

## Stage 1 - voice (working)

Started on the Waveshare ESP32-S3-Touch-LCD-1.54 as a complete voice terminal.
The Waveshare ESP32-P4 7B with TouchDeck has since become the main terminal;
the 1.54 still works but is no longer developed.
You speak -> dual mics -> Wi-Fi -> VM -> AI -> Wi-Fi -> speaker.

- [x] `tars-gateway`: protocol, session, providers, memory, persona, MCP
- [x] Fake device for testing without hardware
- [x] VM `tars-ai` on the LAN, service under systemd
- [x] Board flashed with **our own firmware build** (see `firmware/README.md`)
- [x] Continuous conversation - no button between turns
- [x] Bilingual input: Polish and English are both understood; replies are
      pinned to English (`persona.language: en`) because every Polish Piper
      voice sounded wrong -- `language: auto` brings answering in kind back
- [x] Console-style transcript, no avatar, Polish-capable mono font
- [x] `server.auth_token` enforced
- [x] Latency: 12.3s -> ~0.9s to first audio
- [x] Home control - Home Assistant entities behind an allowlist, decided by
      a separate router model: switches, blinds, light colour and brightness,
      speaker volume, the radio on and off, the robot vacuum, and read-only
      sensors (PC running, power draw, weather, four thermometers)
- [x] Voice tuning - judged through the board's speaker with `/debug/say`;
      grit (`exciter 4.0`, `rasp 0.30`) and a faster tempo (`length_scale
      0.88`) both lost to the clean voice, which stays
- [x] Wake word "hey tars" through MultiNet7, no model training needed --
      on trial; `wn9_computer_tts` is the fallback if it misfires
- [x] "That's all, TARS" ends a conversation
- [x] Second terminal: a Waveshare ESP32-P4 7B (the TouchDeck project) talks to
      the same gateway as a plain xiaozhi client and shares the board's
      memory through `memory.aliases`; better mics and speaker than the 1.54"
- [x] Persona styles: `classic` (original) and `calm` (terser, humour nearly
      off), switched live by voice ("TARS, calm mode") or `/debug/persona`
      -- calm on trial
- [ ] Strip the Chinese fonts and emoji from the assets partition

**Cost: 0 zł.** Hardware was on hand; Groq, Whisper and Piper are free.

### House control

TARS switches and dims a dozen lights and devices, moves the blinds, sets the
speaker volume, switches the radio, sends the vacuum out, and reads the PC's
state, power meters, the weather and four thermometers. The allowlist generates
the tool schema, so the 3D printer and the dishwasher are unreachable by
construction rather than by instruction, and no `entity_id` ever reaches a
prompt.

Choosing the tool is not the persona's job. Measured on this allowlist, the
persona model picks correctly 5/9 with an empty history and 2/9 once a
conversation has any -- in plain text, with annotations, and with proper
`tool_calls` alike. Two independent causes were found and fixed first: the
persona told the model to begin every reply with an emotion tag, which is an
instruction to start with text and therefore never to call a tool (1/4 -> 4/4
on rewording), and memory stored tool turns as bare sentences, which taught the
model that speaking is acting (5/9 -> 0/9). The ceiling still sat near half.

So `gpt-oss-20b` routes: no persona, no history, `tool_choice="required"`, and a
`no_action` tool so abstention is available. It scored 12/12 on commands and
8/8 on sentences that only look like commands, including "turn off the 3D
printer". It runs concurrently with the persona's stream, so first audio is
unchanged, and its daily token budget is separate -- when the persona model is
spent, the house still obeys and TARS says why he cannot answer.

Gemini was measured as an alternative on the same day and rejected: 14.5 s,
12.2 s, then a 503 after 76.9 s, and `reasoning_effort: none` did not stop it
spending an entire token budget thinking before saying nothing.

### Measured latency budget

| Stage | Time | Notes |
|---|---|---|
| ASR - Groq `whisper-large-v3-turbo` | 0.19s | faster *and* more accurate than local `base.en` |
| LLM - Groq `qwen/qwen3.8-27b` | 0.3-0.6s | chosen for character over obedience |
| TTS - local Piper | 0.09s | never leaves the LAN |
| **to first audio** | **~0.9s** | |

Everything here was measured, never assumed. Each stage had a surprise in it:
a `-latest` model alias silently pointed at an overloaded model, Edge TTS
renders at 24 kHz and broke a pitch filter that assumed 16 kHz, Whisper's
`small.en` cost 3x `base.en` for one preposition, and Groq reports languages as
"english" where faster-whisper says "en" -- which would have had a Polish reply
read aloud by an American voice.

## Stage 2 - the face

Raspberry Pi 4 (2 GB) takes the 5" screen and the camera. No AI on the Pi: a
thin client rendering TARS's UI plus a camera service that pushes a frame only
when the gateway asks to see something. 2 GB is plenty for that.

Blocked on: exact screen model and camera model, to check against the V3 STLs.

## Stage 3 - the body

Print the full TARS-AI Community V3 with arms. Not the basic version - the
priority is fidelity to the film, and the docs recommend routing the arm wiring
during first assembly because retrofitting means taking it apart again.

All servos get mounted mechanically now (6× MG996R + 4× MG90S) even though
nothing moves yet, along with the PCA9685. Mounting them later means a rebuild.

~380-400 zł of hardware; ~500-600 zł including paint and finishing.

## Stage 4 - motion

A separate ESP32 owns the PCA9685. The gateway never says `servo 3 = 2170 µs`;
it calls `wave_left`, `turn_left`, `stand`. Angle limits, speeds and neutral
positions live on the motion controller, where they can be enforced.

The transport already exists: xiaozhi's device-side MCP supports servo control,
so this is a tool definition rather than a new protocol.

Then: 3S battery, buck converter at ~6.2 V for the servos, and mobility.
+150-250 zł.

## Deliberately not buying

Raspberry Pi 5, Pi 5 cooler, a new 5" screen, OV5647, USB microphone, USB sound
card, USB speaker. The Waveshare board already has mics, codec, amplifier and
speaker; the Proxmox cluster outclasses a Pi 5 by an order of magnitude.

The robot is a terminal, not an AI server. A useful side effect: two TARS
terminals can later share one brain.
