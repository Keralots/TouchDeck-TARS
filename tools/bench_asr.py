#!/usr/bin/env python3
"""Compare speech recognition options on latency and accuracy.

ASR latency is dead air between the person finishing and TARS starting, and the
right trade-off depends on the CPU it lands on and on whether sending audio off
the LAN is acceptable. Measure, do not guess.

    python tools/bench_asr.py                  # local models only
    python tools/bench_asr.py --groq           # add Groq's hosted Whisper
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "gateway"))

from tars.audio import transcode  # noqa: E402
from tars.providers.asr_faster_whisper import FasterWhisperASR  # noqa: E402
from tars.providers.asr_openai import OpenAICompatibleASR  # noqa: E402
from tars.providers.base import ASRProvider  # noqa: E402

# Deliberately awkward: a name, a number spelled as a word, and jargon.
PHRASE = (
    "TARS, set your humour to sixty percent and tell me about the docking sequence."
)
GROQ_URL = "https://api.groq.com/openai/v1"


def word_set(text: str) -> set[str]:
    return {w.strip(".,?!'\"").lower() for w in text.split() if w.strip(".,?!'\"")}


async def render_reference(rate: int = 16000) -> bytes:
    """Speak the probe phrase locally so the test needs no audio fixture."""
    try:
        from tars.providers.tts_piper import PiperTTS

        raw = await PiperTTS().synthesize(PHRASE)
    except Exception:
        from tars.providers.tts_edge import EdgeTTS

        raw = await EdgeTTS().synthesize(PHRASE)
    return await transcode(raw, sample_rate=rate)


async def measure(name: str, asr: ASRProvider, pcm: bytes, duration: float) -> None:
    try:
        await asr.transcribe(pcm, 16000)  # burn the cold pass
        started = time.monotonic()
        transcript = await asr.transcribe(pcm, 16000)
        elapsed = time.monotonic() - started
        text = transcript.text

        expected = word_set(PHRASE)
        got = word_set(text)
        missed = expected - got
        accuracy = f"{len(expected & got)}/{len(expected)} words"
        verdict = "EXACT" if not missed else f"{accuracy}, missed {sorted(missed)}"
        lang = transcript.language or "?"
        print(f"{name:<34}{elapsed:>7.2f}{duration / elapsed:>6.1f}x  [{lang}] {verdict}")
        print(f"{'':<34}{'':>13}  {text}")
    except Exception as exc:
        print(f"{name:<34}   failed: {str(exc)[:60]}")
    finally:
        await asr.aclose()


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", default="base.en,tiny.en,small.en")
    parser.add_argument(
        "--groq",
        action="store_true",
        help="also test Groq's hosted Whisper (sends audio off the LAN)",
    )
    args = parser.parse_args()

    pcm = await render_reference()
    duration = len(pcm) / 32000
    print(f'reference: {duration:.2f}s, "{PHRASE}"\n')
    print(f"{'engine':<34}{'warm':>7}{'xRT':>6}  accuracy")
    print("-" * 96)

    for model in (m.strip() for m in args.models.split(",")):
        await measure(
            f"local faster-whisper {model}",
            FasterWhisperASR(model=model, beam_size=1),
            pcm,
            duration,
        )

    if args.groq:
        key = os.environ.get("GROQ_API_KEY")
        if not key:
            print("\nGROQ_API_KEY is not set; skipping the hosted models")
            return 1
        for model in ("whisper-large-v3-turbo", "whisper-large-v3"):
            await measure(
                f"groq {model}",
                OpenAICompatibleASR(
                    base_url=GROQ_URL, model=model, api_key=key, language="en"
                ),
                pcm,
                duration,
            )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
