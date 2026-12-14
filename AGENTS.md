# Notes for coding agents

This file is for an automated assistant asked to install, configure or change
this project. People should start with [README.md](README.md).

## What this is

`tars-gateway` (in `gateway/`) is a Python server speaking the XiaoZhi
WebSocket protocol. A Waveshare ESP32-P4 7B running
[TouchDeck](https://github.com/Keralots/TouchDeck) connects to it as a voice
terminal. The gateway does speech-to-text, the language model, text-to-speech
and memory. Nothing in this repo is flashed to the TouchDeck.

## Installing for a user

Ask the user for these first; they cannot be generated:

1. A Groq API key (https://console.groq.com).
2. The machine that will run the gateway, reachable from the deck on TCP 8000.
3. Whether they want a device token (recommended unless the LAN is trusted).
4. Only if they want house control: a Home Assistant long-lived access token
   and which entities TARS may touch.
5. A password for the settings panel (`TARS_ADMIN_PASSWORD`), if they want it.

Then, on a Linux machine with Docker and Compose:

```bash
cp .env.example .env          # GROQ_API_KEY, TARS_AUTH_TOKEN (may stay empty)
docker compose up -d --build
curl -s http://localhost:8003/health
```

`/health` answering means the gateway is up. The first start downloads Piper
voices into `./data`; `docker compose logs -f tars` shows progress and errors.

On Proxmox, use a VM (see "Running on Proxmox" in the README). Without Docker,
`deploy/setup-vm.sh` installs a systemd service on Ubuntu 24.04.

The last step happens on the deck and the user must do it in the TouchDeck web
portal: **AI Agent** page, **Enable the AI agent**, backend **Custom server
(xiaozhi)**, address `ws://<gateway-ip>:8000/xiaozhi/v1/`, token equal to
`TARS_AUTH_TOKEN`; then a tile via **+ Add AI agent**. Give them these exact
values.

## When it does not work

| Symptom | Look at |
|---|---|
| `config references ${X} but that variable is not set` | `.env` lacks `X`; every `${X}` in the config must be defined, even as empty |
| Deck shows an error right after the tap | gateway log: `rejecting websocket path` (address must end in `/xiaozhi/v1/`) or `bad or missing token` |
| Deck connects, no answer | gateway log for the Groq call; a 429 means the free-tier limit |
| First answer slow, later ones fine | Piper voice download on first use |

## Changing the configuration

With `TARS_ADMIN_PASSWORD` set, the panel at `http://<gateway-ip>:8003/admin/`
covers persona, memory and the Home Assistant allowlist, and is the easiest
route for a user. It saves to `data/settings.json`, which wins over
`config.yaml`; delete a section there (or use the panel's reset) to fall back.

Copy `gateway/config.example.yaml` to `./config.yaml`, uncomment its volume
line in `docker-compose.yml`, edit, then `docker compose up -d`. Every option
is commented in the file and described in `gateway/README.md`. Home Assistant
is off by default; `gateway/examples/home-assistant.yaml` is a full allowlist
to adapt. Entity ids must come from the user's Home Assistant, never invented.

## Working on the code

- Tests: `cd gateway && python -m pytest`. They stub ASR, LLM, TTS and Opus,
  so they need no keys and no libopus.
- `tools/fake_device.py` plays a WAV into a running gateway as a device would.
- Providers live in `gateway/tars/providers/`; a new backend is a module there
  plus a branch in `providers/__init__.py`.
- Never commit `.env`, `config.yaml`, `data/` or real entity ids, addresses or
  tokens; config values that are secrets go through `${VAR}`.
