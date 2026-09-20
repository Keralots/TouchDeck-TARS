#!/usr/bin/env python3
"""Measure Whisper model size and beam width against wall-clock latency.

ASR latency is the single biggest contributor to how alive TARS feels, and the
right trade-off depends on the CPU it lands on. Measure, do not guess.

    python tools/bench_asr.py
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "gateway"))

from tars.audio import transcode  # noqa: E402
from tars.providers.asr_faster_whisper import FasterWhisperASR  # noqa: E402
from tars.providers.tts_edge import EdgeTTS  # noqa: E402

PHRASE = "Everybody good? Plenty of slaves for my robot colony."


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", default="small.en,base.en,tiny.en")
    parser.add_argument("--beams", default="5,1")
    args = parser.parse_args()

    audio = await EdgeTTS().synthesize(PHRASE)
    pcm = await transcode(audio, sample_rate=16000)
    duration = len(pcm) / 32000
    print(f'reference: {duration:.2f}s of speech, "{PHRASE}"\n')
    print(f"{'model':<10}{'beam':>5}{'warm':>8}{'xRT':>7}   transcript")
    print("-" * 78)

    for model in args.models.split(","):
        for beam in (int(b) for b in args.beams.split(",")):
            asr = FasterWhisperASR(model=model.strip(), beam_size=beam)
            # Burn one pass so the measured run is not paying for model load.
            await asr.transcribe(pcm, 16000)

            started = time.monotonic()
            text = await asr.transcribe(pcm, 16000)
            elapsed = time.monotonic() - started

            verdict = (
                "EXACT"
                if text.strip().lower() == PHRASE.lower()
                else f'"{text}"'
            )
            print(
                f"{model:<10}{beam:>5}{elapsed:>8.2f}"
                f"{duration / elapsed:>6.2f}x   {verdict}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
