# TouchDeck-TARS

A voice brain with the personality of TARS from Interstellar. Tap a tile on a
[TouchDeck](https://github.com/Keralots/TouchDeck) display, ask something, and
TARS answers out loud: dry, honest to 90%, with a humour setting you can turn
down when it gets too much.

The display is only a terminal. Speech recognition, the language model, the
voice and the memory all run in `tars-gateway`, a small Python server you host
yourself on your network; a Linux machine with Docker is the easy path.

## What it does

- **Talks in TARS's voice.** Local Piper TTS with a pitch and grit chain tuned
  toward the film, and two persona styles: `classic`, and `calm` for one-sentence
  answers without the quips. Switch them by voice or over HTTP.
- **English and Polish.** Answers in the language you asked in, with a voice
  for each.
- **Remembers.** Conversations are kept per device in SQLite and summarised as
  they grow.
- **Controls the house, carefully.** With Home Assistant connected, TARS can
  switch, dim, open, read and report only what you list in an allowlist. A
  separate model decides when a sentence is a command, which keeps the
  persona's banter from flipping switches.
- **Cheap to run.** Speech-to-text, the persona and the command router run on
  Groq, which has a free tier. Everything can be swapped for any
  OpenAI-compatible endpoint or run locally (faster-whisper, Ollama).

## Devices

| Device | Status |
|---|---|
| Waveshare ESP32-P4 7B with [TouchDeck](https://github.com/Keralots/TouchDeck) firmware | **Recommended.** The AI agent tile talks to this server. |
| Waveshare ESP32-S3-Touch-LCD-1.54 with a `78/xiaozhi-esp32` build | Works, no longer developed. It was the test bench; see [`firmware/`](firmware/README.md). |
| Other xiaozhi-protocol clients | Should work, untested. |

## Quick start

**1. Flash TouchDeck** on the Waveshare 7B from the browser at
[touchdeck.stolaris.dev](https://touchdeck.stolaris.dev) and set it up as its
own guide describes.

**2. Run the gateway** on a machine on the same network:

```bash
git clone https://github.com/Keralots/TouchDeck-TARS.git
cd TouchDeck-TARS
cp .env.example .env     # put your Groq key in GROQ_API_KEY
docker compose up -d
curl http://localhost:8003/health
```

The first start downloads the Piper voices into `./data`, so the first answer
takes a moment longer.

**3. Connect the deck.** In the TouchDeck portal open **AI Agent**, turn on
**Enable the AI agent**, choose **Custom server (xiaozhi)** and enter:

- Address: `ws://<gateway-ip>:8000/xiaozhi/v1/`
- Token: the `TARS_AUTH_TOKEN` from your `.env`, or empty if you left it empty

Then add a tile with **+ Add AI agent**, tap it and talk.

## Running on Proxmox

- **A VM with Docker (recommended).** Create a Debian or Ubuntu VM, install
  Docker in it and follow step 2 above inside the VM. The Proxmox docs
  recommend running Docker in a QEMU VM rather than on the host.
- **A VM without Docker.** On the Proxmox node,
  `IP=192.168.1.10/24 GATEWAY=192.168.1.1 SSHKEY=/root/your-key.pub ./deploy/vm-create.sh`
  creates an Ubuntu 24.04 cloud-init VM (check `VMID`, `STORAGE` and `BRIDGE`
  at the top of the script). Inside the VM,
  `git clone https://github.com/Keralots/TouchDeck-TARS.git ~/TARS` and run
  `~/TARS/deploy/setup-vm.sh`: it installs the gateway as the `tars-gateway`
  systemd service and prints the remaining steps.

## Make it yours

### Settings panel

Set `TARS_ADMIN_PASSWORD` in `.env`, restart, and open
`http://<gateway-ip>:8003/admin/`. From there you can:

- see which devices are connected, which models run, and recent errors;
- change TARS's style, humour, honesty and language, and hear the voice;
- pick the Home Assistant devices TARS may control from your own entity list,
  with the names he should answer to (needs `HA_TOKEN` in `.env`);
- read or forget what he remembers, and let two devices share one memory.

What the panel saves goes to `data/settings.json` and wins over
`config.yaml`; each page can reset back to it. The panel runs over plain HTTP:
keep port 8003 on your LAN, or put it behind a reverse proxy with HTTPS
before reaching it from outside.

### Config file

For everything else, copy `gateway/config.example.yaml` to `./config.yaml`, uncomment the
`config.yaml` line in `docker-compose.yml` and restart. From there:

- **Home Assistant by hand:** set `HA_TOKEN` in `.env` and build an allowlist
  from [`gateway/examples/home-assistant.yaml`](gateway/examples/home-assistant.yaml).
- **Voice, persona, models, memory:** every option is explained in
  [`gateway/README.md`](gateway/README.md).

Without Docker, the gateway runs from a Python virtualenv; see
[`gateway/README.md`](gateway/README.md#run).

## Privacy

With the default config, what you say is sent to Groq for transcription and
the reply is generated there. The voice is rendered locally. To keep audio on
your network, switch ASR to the local `faster_whisper` block in the config.

Port 8003 serves unauthenticated debug endpoints. Keep it on your LAN.

## Layout

| Path | What |
|---|---|
| `gateway/` | `tars-gateway`, the brain: XiaoZhi WebSocket server, providers, persona, memory, Home Assistant |
| `tools/` | Benchmarks, a self-check, and a fake device for testing without hardware |
| `firmware/` | Notes and build script for the legacy ESP32-S3 1.54 board |
| `deploy/` | The author's Proxmox VM and systemd setup, an alternative to Docker |
| `docs/` | Architecture, roadmap and the XiaoZhi protocol references |

## License

MIT, see [LICENSE](LICENSE). The protocol references in `docs/reference/` come
from [`78/xiaozhi-esp32`](https://github.com/78/xiaozhi-esp32), also MIT.
