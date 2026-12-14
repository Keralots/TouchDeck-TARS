# GPTARS

A TARS (Interstellar) replica with a real voice-AI brain.

The robot is a **terminal**, not a server. All AI runs on a Proxmox VM;
the ESP32 and (later) the Raspberry Pi only capture audio/video and render state.

## Layout

| Path | What |
|---|---|
| `gateway/` | `tars-gateway` - the brain. Python asyncio server speaking the XiaoZhi WebSocket protocol. |
| `firmware/` | ESP32-S3 firmware notes and board config (fork of `78/xiaozhi-esp32`). |
| `tools/` | Dev tooling, incl. a fake device for testing the gateway without hardware. |
| `deploy/` | VM provisioning and systemd units. |
| `docs/` | Architecture, decisions, and vendored protocol references. |

## Status

Stage 1 - voice conversation on the Waveshare ESP32-S3-Touch-LCD-1.54, plus a
Waveshare ESP32-P4 7B (TouchDeck project) as a second terminal on the same brain.
Mechanics (TARS-AI Community V3) come later; see `docs/roadmap.md`.

## Quick start

See `docs/architecture.md` for the why, `gateway/README.md` for running the brain.
