# Roadmap

Ordering principle: prove the brain before printing 1.5 kg of PETG.

## Stage 1 — voice (working)

Waveshare ESP32-S3-Touch-LCD-1.54 as a complete voice terminal.
You speak -> dual mics -> Wi-Fi -> VM -> AI -> Wi-Fi -> speaker.

- [x] `tars-gateway`: protocol, session, providers, memory, persona
- [x] Fake device for testing without hardware
- [x] VM `tars-ai` at 192.168.1.10, service under systemd
- [x] Local Whisper — audio never leaves the LAN
- [x] Board flashed and pointed at the gateway (see `firmware/README.md`)
- [x] Real conversations on real hardware, persona intact
- [x] Latency: 12.3s -> 1.42s to first audio
- [ ] English firmware (all prebuilts are Chinese; build our own)
- [ ] Voice tuning — raspier and faster, judged through the board's speaker
- [ ] Wake word
- [ ] `server.auth_token`

**Cost: 0 zł.** Hardware was all on hand; Groq and Whisper and Piper are free.

### Measured latency budget

| Stage | Time | Notes |
|---|---|---|
| ASR (`base.en`, int8, local) | 0.72s | the largest remaining piece |
| LLM first token (Groq qwen3.8-27b) | 0.60s | was 8.63s on an overloaded Gemini alias |
| TTS + ffmpeg (Piper, local) | 0.09s | was ~1.5s over the network |
| **to first audio** | **1.42s** | |

Everything here was measured, never assumed. Each of the three had a surprise
in it: the Gemini alias silently pointed at an overloaded model, Edge TTS
renders at 24 kHz and broke a pitch filter that assumed 16 kHz, and Whisper's
`small.en` cost 3x `base.en` for one preposition of accuracy.

## Stage 2 — the face

Raspberry Pi 4 (2 GB) takes the 5" screen and the camera. No AI on the Pi: a
thin client rendering TARS's UI plus a camera service that pushes a frame only
when the gateway asks to see something. 2 GB is plenty for that.

Blocked on: exact screen model and camera model, to check against the V3 STLs.

## Stage 3 — the body

Print the full TARS-AI Community V3 with arms. Not the basic version — the
priority is fidelity to the film, and the docs recommend routing the arm wiring
during first assembly because retrofitting means taking it apart again.

All servos get mounted mechanically now (6× MG996R + 4× MG90S) even though
nothing moves yet, along with the PCA9685. Mounting them later means a rebuild.

~380-400 zł of hardware; ~500-600 zł including paint and finishing.

## Stage 4 — motion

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
