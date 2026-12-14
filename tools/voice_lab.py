#!/usr/bin/env python3
"""Render one line under several voice presets into a single comparison file.

Judging raw voices is misleading: the pitch and formant shift changes a voice
enough that the best raw candidate is not always the best finished one. This
renders the *finished* article - engine, voice and effects together - with a
spoken index before each take, so the choice is made on what ships.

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
from tars.providers.tts_piper import PiperTTS  # noqa: E402

LINE = (
    "I have a cue light I can use to show you when I am joking, if you like. "
    "Ninety percent honesty. Plenty of slaves for my robot colony."
)

RATE = 24000
GAP = b"\x00" * (RATE * 2 // 2)

# (label, piper voice, length_scale, VoiceEffects)
PRESETS: list[tuple[str, str, float, VoiceEffects]] = [
    (
        "one. ryan, clean",
        "en_US-ryan-medium", 0.95,
        VoiceEffects(pitch_scale=0.93),
    ),
    (
        "two. ryan, with grit",
        "en_US-ryan-medium", 0.92,
        VoiceEffects(pitch_scale=0.93, exciter=2.5, rasp=0.18, lowpass_hz=8500),
    ),
    (
        "three. alan, clean",
        "en_GB-alan-medium", 0.95,
        VoiceEffects(pitch_scale=0.93),
    ),
    (
        "four. alan, with grit",
        "en_GB-alan-medium", 0.92,
        VoiceEffects(pitch_scale=0.93, exciter=2.5, rasp=0.18, lowpass_hz=8500),
    ),
    (
        "five. alan, harsher and faster",
        "en_GB-alan-medium", 0.88,
        VoiceEffects(
            pitch_scale=0.95, exciter=4.0, rasp=0.30, lowpass_hz=9000, drive=1.7
        ),
    ),
]


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--line", default=LINE)
    parser.add_argument("--out", default="voice-compare.wav")
    args = parser.parse_args()

    announcer = EdgeTTS(voice="en-US-AriaNeural")
    pieces: list[bytes] = []

    for label, voice, length_scale, effects in PRESETS:
        spoken_label = await announcer.synthesize(label)
        pieces.append(await transcode(spoken_label, sample_rate=RATE))
        pieces.append(GAP)

        raw = await PiperTTS(voice=voice, length_scale=length_scale).synthesize(
            args.line
        )
        take = await transcode(
            raw, sample_rate=RATE, filter_chain=effects.filter_chain(RATE)
        )
        pieces += [take, GAP, GAP]

        settings = {
            k: v
            for k, v in asdict(effects).items()
            if k != "enabled" and v not in (0, 0.0)
        }
        print(f"{label:<32} {voice:<22} length={length_scale}  {settings}")

    Path(args.out).write_bytes(pcm_to_wav(b"".join(pieces), RATE))
    print(f"\nwrote {sum(len(p) for p in pieces) / (RATE * 2):.1f}s to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
