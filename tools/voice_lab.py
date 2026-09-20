#!/usr/bin/env python3
"""Render one line under several voice presets into a single comparison file.

Tuning a voice by editing config and restarting the service is far too slow a
loop to hear small differences. This renders the candidates back to back with
a spoken index before each, so they can be judged in one listen.

    python tools/voice_lab.py --out compare.wav
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import asdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "gateway"))

from tars.audio import VoiceEffects, pcm_to_wav, transcode  # noqa: E402
from tars.providers.tts_edge import EdgeTTS  # noqa: E402

LINE = (
    "I have a cue light I can use to show you when I am joking, if you like. "
    "Ninety percent honesty. Plenty of slaves for my robot colony."
)

RATE = 16000
GAP = b"\x00" * (RATE * 2 // 2)  # half a second between takes

# Each preset is (label, edge-tts rate, VoiceEffects). The first is the current
# configured setting, so there is always a reference to judge against.
PRESETS: list[tuple[str, str, VoiceEffects]] = [
    ("one. current", "-4%", VoiceEffects(pitch_scale=0.93)),
    ("two. faster, light grit", "+8%", VoiceEffects(pitch_scale=0.93, exciter=2.0, rasp=0.12, lowpass_hz=7900)),
    ("three. faster, more grit", "+10%", VoiceEffects(pitch_scale=0.94, exciter=3.0, rasp=0.22, lowpass_hz=8000, drive=1.6)),
    ("four. harsh", "+12%", VoiceEffects(pitch_scale=0.95, exciter=4.0, rasp=0.32, lowpass_hz=8000, drive=1.8)),
]


async def render(voice: str, rate: str, effects: VoiceEffects, text: str) -> bytes:
    raw = await EdgeTTS(voice=voice, rate=rate).synthesize(text)
    return await transcode(
        raw, sample_rate=RATE, filter_chain=effects.filter_chain(RATE)
    )


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice", default="en-US-AndrewNeural")
    parser.add_argument("--line", default=LINE)
    parser.add_argument("--out", default="voice-compare.wav")
    args = parser.parse_args()

    pieces: list[bytes] = []
    for label, rate, effects in PRESETS:
        # A plain spoken index, so the takes stay distinguishable by ear.
        announce = await render(
            "en-US-AriaNeural", "+0%", VoiceEffects(enabled=False), label
        )
        take = await render(args.voice, rate, effects, args.line)
        pieces += [announce, GAP, take, GAP, GAP]

        settings = {k: v for k, v in asdict(effects).items() if k != "enabled"}
        print(f"{label:<26} rate={rate:<5} {settings}")

    Path(args.out).write_bytes(pcm_to_wav(b"".join(pieces), RATE))
    total = sum(len(p) for p in pieces) / (RATE * 2)
    print(f"\nwrote {total:.1f}s to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
