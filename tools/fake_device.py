#!/usr/bin/env python3
"""Pretend to be the ESP32 so the gateway can be exercised without hardware.

Sends a WAV file as Opus frames exactly the way the firmware does, prints every
control message the gateway sends back, and writes the spoken reply to a file.

    python tools/fake_device.py --wav question.wav --url ws://127.0.0.1:8000/xiaozhi/v1/

Any WAV works; it is resampled to 16 kHz mono on the way in.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import wave
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "gateway"))

from tars.opus import Decoder, Encoder  # noqa: E402

SAMPLE_RATE = 16000
FRAME_MS = 60
FRAME_BYTES = SAMPLE_RATE * FRAME_MS // 1000 * 2

HELLO = {
    "type": "hello",
    "version": 1,
    "features": {"mcp": True, "aec": True},
    "transport": "websocket",
    "audio_params": {
        "format": "opus",
        "sample_rate": SAMPLE_RATE,
        "channels": 1,
        "frame_duration": FRAME_MS,
    },
}


def load_pcm(path: Path) -> bytes:
    """Decode any WAV to 16 kHz mono s16le via ffmpeg."""
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-i", str(path),
            "-f", "s16le", "-acodec", "pcm_s16le",
            "-ac", "1", "-ar", str(SAMPLE_RATE), "pipe:1",
        ],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"ffmpeg failed: {result.stderr.decode(errors='replace')}")
    return result.stdout


async def run(args: argparse.Namespace) -> int:
    try:
        from websockets.asyncio.client import connect
    except ImportError:
        raise SystemExit("pip install websockets") from None

    pcm = load_pcm(Path(args.wav))
    print(f"loaded {len(pcm) / (SAMPLE_RATE * 2):.2f}s of audio")

    headers = {
        "Device-Id": args.device_id,
        "Client-Id": "fake-device-0001",
        "Protocol-Version": "1",
    }
    if args.token:
        headers["Authorization"] = f"Bearer {args.token}"

    encoder = Encoder(SAMPLE_RATE)
    decoder = Decoder(SAMPLE_RATE)
    reply = bytearray()

    async with connect(args.url, additional_headers=headers) as websocket:
        await websocket.send(json.dumps(HELLO))
        greeting = json.loads(await asyncio.wait_for(websocket.recv(), timeout=10))
        print("<- hello:", greeting)
        session_id = greeting.get("session_id", "")

        await websocket.send(
            json.dumps(
                {
                    "session_id": session_id,
                    "type": "listen",
                    "state": "start",
                    "mode": "manual",
                }
            )
        )

        # Pace the uplink like a real microphone, so server-side timing
        # assumptions get tested rather than bypassed.
        for offset in range(0, len(pcm), FRAME_BYTES):
            frame = pcm[offset : offset + FRAME_BYTES]
            if len(frame) < FRAME_BYTES:
                frame += b"\x00" * (FRAME_BYTES - len(frame))
            await websocket.send(encoder.encode(frame))
            await asyncio.sleep(FRAME_MS / 1000.0)

        await websocket.send(
            json.dumps(
                {"session_id": session_id, "type": "listen", "state": "stop"}
            )
        )
        print("-> utterance sent, waiting for reply")

        while True:
            try:
                message = await asyncio.wait_for(
                    websocket.recv(), timeout=args.timeout
                )
            except asyncio.TimeoutError:
                print("!! timed out waiting for the gateway")
                break

            if isinstance(message, bytes):
                reply.extend(decoder.decode(message))
                continue

            payload = json.loads(message)
            print("<-", json.dumps(payload, ensure_ascii=False))
            if payload.get("type") == "tts" and payload.get("state") == "stop":
                break

    if reply:
        out = Path(args.out)
        with wave.open(str(out), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(SAMPLE_RATE)
            handle.writeframes(bytes(reply))
        print(f"wrote {len(reply) / (SAMPLE_RATE * 2):.2f}s of speech to {out}")
    else:
        print("!! no audio came back")
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wav", required=True, help="WAV file to speak")
    parser.add_argument("--url", default="ws://127.0.0.1:8000/xiaozhi/v1/")
    parser.add_argument("--token", default=None, help="bearer token, if the gateway wants one")
    parser.add_argument("--device-id", default="aa:bb:cc:dd:ee:ff")
    parser.add_argument("--out", default="reply.wav")
    parser.add_argument("--timeout", type=float, default=45.0)
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
