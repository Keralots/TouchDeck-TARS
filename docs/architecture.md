# Architecture

```
                              ┌─────────────────────────────┐
   ┌──────────────────┐  WS   │ Docker host or VM           │
   │ Waveshare P4 7B  │◄─────►│                             │
   │ TouchDeck        │ Opus  │   tars-gateway (Python)     │
   │ (main terminal)  │       │    ├─ session state machine │
   └──────────────────┘       │    ├─ ASR  provider         │
                              │    ├─ LLM  provider         │
   ┌──────────────────┐  WS   │    ├─ TTS  provider + FX    │
   │ ESP32-S3 1.54"   │◄─────►│    ├─ memory (SQLite)       │
   │ xiaozhi firmware │ Opus  │    ├─ Home Assistant        │
   │ (legacy)         │       │    └─ tools (MCP)           │
   └──────────────────┘       └─────────────────────────────┘
```

## Why this shape

The device does the hard real-time work that only it can do: capturing
speech, deciding when a sentence has ended (VAD), and Opus encoding; the
1.54 board adds echo cancellation on the ES7210 and an ESP-SR wake word. Everything downstream of "here is a clean utterance" is ordinary
server work and belongs where there is CPU and RAM.

Consequence: any number of terminals can share one brain. The Waveshare
ESP32-P4 7B running [TouchDeck](https://github.com/Keralots/TouchDeck) is the
main one and connects as a plain xiaozhi client. The ESP32-S3 1.54 was the
first test bench; it still works but is no longer developed. Through
`memory.aliases` two terminals can carry on one conversation.

## Firmware: reuse, do not rewrite

This section is about the legacy 1.54 board. TouchDeck has its own firmware
and speaks the same protocol.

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
`{"type":"mcp"}` carries JSON-RPC 2.0 for tool calls in both directions -
this is the channel the servos will use in Stage 4.

## Provider abstraction

ASR, LLM and TTS are interfaces, not commitments. The default wiring targets
OpenAI-compatible HTTP so the same code runs against Gemini's compatibility
endpoint, a local faster-whisper server, or Ollama, with no code change.
