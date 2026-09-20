# tars-gateway

The brain. An asyncio server that speaks the XiaoZhi WebSocket protocol, so the
stock `78/xiaozhi-esp32` firmware talks to it without modification.

## What a turn looks like

```
device: listen start + Opus frames
  -> decode to PCM, buffer until "listen stop" (or ~720 ms of silence)
  -> ASR                       -> {"type":"stt"}
  -> LLM (streamed)            -> {"type":"llm","emotion":...}
  -> per sentence: TTS -> ffmpeg voice FX -> Opus -> binary frames
  -> {"type":"tts","state":"stop"}
```

Sentences are spoken as they finish rather than after the full reply. That, and
nothing else, is what makes it feel live.

## Requirements

- Python 3.11+
- `libopus0` — the Opus binding is ctypes against the system library
- `ffmpeg` — transcoding and the voice colouring

```bash
sudo apt install libopus0 ffmpeg
```

## Run

```bash
python -m venv .venv && ./.venv/bin/pip install -e ".[dev]"
cp config.example.yaml config.yaml   # then edit it
./.venv/bin/python -m tars --config config.yaml --log-level DEBUG
```

Two ports open: the WebSocket on 8000 and an HTTP endpoint on 8003 serving
`/xiaozhi/ota/` (what points the device at us) and `/health`.

## Test without hardware

```bash
python tools/fake_device.py --wav question.wav --url ws://127.0.0.1:8000/xiaozhi/v1/
```

It sends a WAV as paced Opus frames exactly as the firmware does, prints every
control message, and writes the reply to `reply.wav`.

```bash
./.venv/bin/python -m pytest
```

The suite stubs ASR/LLM/TTS and the codec, so it needs no keys and no libopus.

## Configuration notes

**`server.auth_token`** — the device sends it as `Authorization: Bearer`. Null
disables the check, which is only acceptable on a trusted LAN. The gateway logs
a warning when it starts that way.

**`server.public_host`** — baked into the WebSocket URL handed to the device by
the OTA endpoint, so it must be the address the *device* can reach.

**`tts.effects`** — `pitch_scale` below 1 lowers pitch and shifts formants down
with it, which is what reads as a larger body rather than a slowed-down human.
The tempo is corrected back so speech rate is unchanged. Start at 0.93 and tune
by ear; below about 0.85 it stops sounding like a person.

**`persona.humor` / `persona.honesty`** — rewrite the system prompt rather than
selecting between prompts, so the voice stays continuous across the range.

## Swapping providers

Everything is behind an interface in `tars/providers/`. The defaults target
OpenAI-compatible HTTP, so these all work with a config change alone:

| Want | `base_url` |
|---|---|
| Gemini (free tier) | `https://generativelanguage.googleapis.com/v1beta/openai` |
| Local Whisper | whatever speaches / faster-whisper-server exposes |
| Ollama | `http://host:11434/v1` |

Adding a genuinely different backend means a module next to the others and a
branch in `tars/providers/__init__.py`.
