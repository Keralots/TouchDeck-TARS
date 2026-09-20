#!/usr/bin/env python3
"""Compare TTS engines and voices on latency, and render a sample of each.

Latency here is not the whole story -- a voice that synthesises in 80 ms but
sounds wrong costs more than it saves -- so this also writes one WAV with every
candidate spoken in turn, announced, for judging by ear.

    python tools/bench_tts.py --out tts-compare.wav
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "gateway"))

from tars.audio import VoiceEffects, pcm_to_wav, transcode  # noqa: E402
from tars.providers.tts_edge import EdgeTTS  # noqa: E402

LINE = "Ninety percent honesty. Plenty of slaves for my robot colony, Cooper."
RATE = 24000
GAP = b"\x00" * (RATE * 2 // 2)

# Deep or dry male voices, the plausible starting points for TARS.
PIPER_VOICES = [
    ("en_US-ryan-high", "en/en_US/ryan/high"),
    ("en_US-ryan-medium", "en/en_US/ryan/medium"),
    ("en_GB-alan-medium", "en/en_GB/alan/medium"),
    ("en_US-hfc_male-medium", "en/en_US/hfc_male/medium"),
]
BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"


def fetch_voice(name: str, path: str, into: Path) -> Path:
    into.mkdir(parents=True, exist_ok=True)
    model = into / f"{name}.onnx"
    if not model.exists():
        for suffix in ("", ".json"):
            url = f"{BASE}/{path}/{name}.onnx{suffix}"
            target = Path(str(model) + suffix)
            print(f"  downloading {target.name}")
            urllib.request.urlretrieve(url, target)
    return model


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="tts-compare.wav")
    parser.add_argument(
        "--voice-dir", default=str(Path.home() / "piper-voices")
    )
    parser.add_argument("--effects", action="store_true", help="apply the TARS FX chain")
    args = parser.parse_args()

    effects = VoiceEffects() if args.effects else VoiceEffects(enabled=False)
    chain = effects.filter_chain(RATE)
    pieces: list[bytes] = []
    announcer = EdgeTTS(voice="en-US-AriaNeural")

    async def announce(label: str) -> None:
        raw = await announcer.synthesize(label)
        pieces.append(await transcode(raw, sample_rate=RATE))
        pieces.append(GAP)

    print(f"{'engine/voice':<26}{'synth':>8}{'xRT':>8}")
    print("-" * 44)

    raw = await EdgeTTS(voice="en-US-AndrewNeural").synthesize(LINE)
    started = time.monotonic()
    raw = await EdgeTTS(voice="en-US-AndrewNeural").synthesize(LINE)
    elapsed = time.monotonic() - started
    pcm = await transcode(raw, sample_rate=RATE, filter_chain=chain)
    duration = len(pcm) / (RATE * 2)
    print(f"{'edge / Andrew':<26}{elapsed:>8.2f}{duration / elapsed:>7.1f}x")
    await announce("edge t t s, Andrew")
    pieces += [pcm, GAP, GAP]

    from piper import PiperVoice  # noqa: E402

    for name, path in PIPER_VOICES:
        try:
            model = fetch_voice(name, path, Path(args.voice_dir))
            voice = PiperVoice.load(str(model))

            def render() -> tuple[bytes, int]:
                chunks = list(voice.synthesize(LINE))
                return (
                    b"".join(c.audio_int16_bytes for c in chunks),
                    chunks[0].sample_rate,
                )

            render()  # warm the graph
            started = time.monotonic()
            audio, rate = render()
            elapsed = time.monotonic() - started

            wav = pcm_to_wav(audio, rate)
            out = await transcode(wav, sample_rate=RATE, filter_chain=chain)
            duration = len(out) / (RATE * 2)
            print(f"{'piper / ' + name:<26}{elapsed:>8.2f}{duration / elapsed:>7.1f}x")
            await announce(f"piper, {name.split('-')[1]}")
            pieces += [out, GAP, GAP]
        except Exception as exc:
            print(f"{'piper / ' + name:<26}  failed: {str(exc)[:40]}")

    Path(args.out).write_bytes(pcm_to_wav(b"".join(pieces), RATE))
    print(f"\nwrote {sum(len(p) for p in pieces) / (RATE * 2):.1f}s to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
