# tars-gateway

The brain. An asyncio server that speaks the XiaoZhi WebSocket protocol, so
TouchDeck's AI agent and the stock `78/xiaozhi-esp32` firmware both talk to it
without modification.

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
- `libopus0` - the Opus binding is ctypes against the system library
- `ffmpeg` - transcoding and the voice colouring

```bash
sudo apt install libopus0 ffmpeg
```

## Run

With Docker, `docker compose up -d` from the repo root is all of it; see the
root README. Without Docker:

```bash
python -m venv .venv && ./.venv/bin/pip install -e ".[dev,tts-local]"
cp config.example.yaml config.yaml   # then edit it
export GROQ_API_KEY=... TARS_AUTH_TOKEN=   # empty token disables auth
./.venv/bin/python -m tars --config config.yaml --log-level DEBUG
```

Two ports open: the WebSocket on 8000 and an HTTP endpoint on 8003 serving:

| Path | What |
|---|---|
| `/xiaozhi/ota/` | what points the device at us (WebSocket URL + auth token) |
| `GET /health` | connected devices and the live persona |
| `GET/POST /debug/persona` | read or switch persona style and dials live |
| `POST /debug/say` | play a line on a board with trial voice settings |
| `POST /debug/snapshot` | make the board photograph its own screen |
| `/admin/` | the settings panel, only when `TARS_ADMIN_PASSWORD` is set |

Nothing under `/debug/` is saved. Without `TARS_ADMIN_PASSWORD` it is
unauthenticated; with it, `/debug/` needs the password as
`Authorization: Bearer <password>` (or the panel's login cookie). Either way,
keep port 8003 on the LAN.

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

**`server.auth_token`** - the device sends it as `Authorization: Bearer`. Null
disables the check, which is only acceptable on a trusted LAN. The gateway logs
a warning when it starts that way.

**`server.public_host`** - baked into the WebSocket URL handed to the device by
the OTA endpoint, so it must be the address the *device* can reach.

**`tts.effects`** - `pitch_scale` below 1 lowers pitch and shifts formants down
with it, which is what reads as a larger body rather than a slowed-down human.
The tempo is corrected back so speech rate is unchanged. Start at 0.93 and tune
by ear; below about 0.85 it stops sounding like a person.

**`persona.humor` / `persona.honesty`** - rewrite the system prompt rather than
selecting between prompts, so the voice stays continuous across the range.

**`persona.style`** - the one thing that *does* select a different block: the
dials could not make TARS less chatty, because the closing quips and remarks
about the user came from the voice text, not the humour number.

| Style | Voice |
|---|---|
| `classic` | the original, unchanged; dials from config (75 / 90) |
| `calm` | answers and stops, one sentence by default, no closing quips or sarcasm; starts at humour 20 |

Try one live, on every device from the next turn, without a restart:

```bash
curl -X POST <vm-ip>:8003/debug/persona -d '{"style": "calm"}'
curl -X POST <vm-ip>:8003/debug/persona -d '{"style": "calm", "humor": 35}'
curl -X POST <vm-ip>:8003/debug/persona -d '{"style": "classic"}'
```

The same keys work as query parameters, which is the form to use from Windows
PowerShell 5.1 -- it strips the quotes out of a JSON argument to `curl.exe`,
and the gateway answers "Expecting property name enclosed in double quotes":

```powershell
curl.exe -X POST "<vm-ip>:8003/debug/persona?style=calm"
curl.exe -X POST "<vm-ip>:8003/debug/persona?style=calm&humor=35"
curl.exe -X POST "<vm-ip>:8003/debug/persona?style=classic"
```

With `TARS_ADMIN_PASSWORD` set, add `-H "Authorization: Bearer <password>"`.
To make a style stick across restarts, save it in the settings panel.

Or say it. The gateway catches these before the LLM, the way it catches
"that's all", answers with a fixed line and costs no tokens:

| Say | Effect |
|---|---|
| "TARS, calm mode" / "quiet mode" / "tryb spokojny" / "tryb cichy" | `calm` |
| "classic mode" / "normal mode" / "tryb klasyczny" / "tryb normalny" | `classic` |
| "humour 30 percent" / "ustaw poczucie humoru na 30 procent" | humour dial only |

The whole utterance has to be the command (name and "please" allowed), so
"what is calm mode?" is still a question.

Selecting a style resets the dials to its starting point; `classic` returns to
the configured ones. Nothing is persisted -- a restart returns to
`config.yaml`, so make a style permanent there. Measured once against classic:
calm cut small talk to a clause, but explained things in longer, flatter
sentences rather than shorter ones.

**`memory.aliases`** - a second terminal sharing another's conversation. Maps
its Device-Id (MAC) to the one whose memory it uses; the TouchDeck 7B runs this
way against the TARS board. Persona and its style are global, not per device.

## Swapping the talking model

Two blocks sit in `config.yaml` under `llm:`, exactly one uncommented. Comment
the active one, uncomment the other, then restart:

```bash
sudo systemctl restart tars-gateway
```

Check which one took effect - the log line names it, and so does:

```bash
cd ~/TARS/gateway && .venv/bin/python -c "from tars.config import Config; c=Config.load('config.yaml'); print(c.llm.require('model'))"
```

**Groq caps each model at 200k tokens per day and 8k per minute.** Spend qwen's
allowance and TARS goes quiet until it resets; the 429 body says so explicitly,
while the `x-ratelimit-*` headers only describe the per-minute bucket and look
healthy. The tool schema is ~870 tokens on every request that carries one,
which is most of why a day's budget disappears faster than it used to.

The limits are **per model**, so the router running on `gpt-oss-20b` has its own
allowance and keeps working when the persona model has none left. A turn in that
state still switches the lamp; TARS just says he cannot speak.

**Gemini is not the fallback it looks like.** Measured 2026-09-21 on a
three-word prompt: 14.5 s, 12.2 s, then a 503 after 76.9 s. Worse than the
latency, `reasoning_effort: none` does not stop it thinking on
`gemini-3.6-flash` - it returned `finish_reason: length` with
`completion_tokens: 0`, having spent the entire budget before saying anything.
The block stays in the config as a documented dead end.

## Swapping other providers

Everything is behind an interface in `tars/providers/`. The defaults target
OpenAI-compatible HTTP, so these work with a config change alone:

| Want | `base_url` |
|---|---|
| Local Whisper | whatever speaches / faster-whisper-server exposes |
| Ollama | `http://host:11434/v1` |

Adding a genuinely different backend means a module next to the others and a
branch in `tars/providers/__init__.py`.

## House control

`home_assistant:` is an allowlist, and it *generates* the tool schema rather
than filtering what the model produces: an entity that is not listed has no
name the model could say. No `entity_id` reaches a prompt. It is off by
default; `examples/home-assistant.yaml` is a complete allowlist to copy from,
and a device takes four lines.

The tables, each with its own tool: `switches` (on/off; add `brightness: true`
and `color: true` to a light and it is also offered to `set_light`), `covers`,
`media` (volume and mute, capped by `max_volume`), `vacuums`, `buttons`
(infrared presses, which never confirm), `sensors` (read-only, one entity each;
the thermometers in `climate` are read through the same tool). Colours are a
fixed list of names in `homeassistant.py`; the model picks a word and the
gateway owns the RGB. Keys must be unique across all tables.

Every word in the allowlist is sent to the router on every turn. Groq caps the
router model at 8k tokens per minute, and the schema is ~1.7k tokens, so keep
descriptions short and leave them out where the key already says it.

`router:` names the model that decides which tool to call. It is deliberately
not the persona model: measured on this allowlist, the persona picks the right
tool 5/9 with an empty history and 2/9 once a conversation has any, in every
memory format tried, while `gpt-oss-20b` scored 12/12 with 8/8 correct
abstentions. The router sees no persona and no history, runs with
`tool_choice="required"` plus a `no_action` tool, and runs concurrently with the
persona's stream so first audio is unchanged.

Without a `router:` block the persona keeps the tools itself. That path works
and is tested, but the gateway logs a warning at startup, because the numbers
above are what it is choosing.
