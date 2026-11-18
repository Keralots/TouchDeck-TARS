# Architecture

```
                         ┌─────────────────────────────┐
                         │   Proxmox VM: tars-ai       │
                         │   Ubuntu 24.04              │
                         │                             │
   ┌────────────┐  WS    │   tars-gateway (Python)     │
   │ ESP32-S3   │◄──────►│    ├─ session state machine │
   │ LCD 1.54"  │  Opus  │    ├─ ASR  provider         │
   │            │        │    ├─ LLM  provider         │
   │ 2× mic     │        │    ├─ TTS  provider + FX    │
   │ speaker    │        │    ├─ memory (SQLite)       │
   │ ES7210 AEC │        │    └─ tools (MCP)           │
   │ ESP-SR WW  │        └─────────────────────────────┘
   └────────────┘
```

## Why this shape

The device does the hard real-time work that only it can do: acoustic echo
cancellation on the ES7210, wake-word detection via ESP-SR, VAD, and Opus
encoding. Everything downstream of "here is a clean utterance" is ordinary
server work and belongs where there is CPU and RAM.

Consequence: two TARS terminals can share one brain -- and do. A Waveshare
ESP32-P4 7B (the separate TouchDeck project) connects as a second plain xiaozhi
client and, through `memory.aliases`, carries on the board's conversation.

## Firmware: reuse, do not rewrite

`78/xiaozhi-esp32` (MIT, 30k★) already supports this exact board and solves
AEC + wake word + Opus + LCD UI + device-side MCP for servo/GPIO control.
Writing that from scratch is weeks of work on a solved problem.

We therefore **keep the firmware and write our own server**. The XiaoZhi
WebSocket protocol is documented (`docs/reference/xiaozhi-websocket.md`) and
small: a JSON control channel plus binary Opus frames.

This also means the firmware never needs to know it is talking to TARS.

## Protocol summary

Device connects with headers `Authorization`, `Protocol-Version`, `Device-Id`
(MAC), `Client-Id` (UUID), then:

1. device → `{"type":"hello", ...}` announcing audio params and features
2. server → `{"type":"hello","transport":"websocket","session_id":...}`
3. device → `{"type":"listen","state":"start","mode":"auto"}` + binary Opus
4. server → `{"type":"stt","text":...}` then `{"type":"tts","state":"start"}`
   + binary Opus, then `{"type":"tts","state":"stop"}`

`{"type":"llm","emotion":...}` drives the face on the LCD.
`{"type":"mcp"}` carries JSON-RPC 2.0 for tool calls in both directions —
this is the channel the servos will use in Stage 4.

## Provider abstraction

ASR, LLM and TTS are interfaces, not commitments. The default wiring targets
OpenAI-compatible HTTP so the same code runs against Gemini's compatibility
endpoint, a local faster-whisper server, or Ollama, with no code change.
