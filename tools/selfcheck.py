#!/usr/bin/env python3
"""Exercise every external dependency the gateway needs, one at a time.

Run it after provisioning or whenever a turn misbehaves -- it tells you which
link in the chain is broken instead of leaving you reading a stack trace.

    python tools/selfcheck.py --config gateway/config.yaml
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "gateway"))

from tars.audio import VoiceEffects, pcm_to_wav, transcode  # noqa: E402
from tars.config import Config, ConfigError  # noqa: E402
from tars.persona import Persona, split_emotion  # noqa: E402
from tars.providers import build_asr, build_llm, build_tts  # noqa: E402

PHRASE = "Everybody good? Plenty of slaves for my robot colony."

PASS = "  ok  "
FAIL = " FAIL "


class Report:
    def __init__(self) -> None:
        self.failures = 0

    def ok(self, name: str, detail: str = "") -> None:
        print(f"[{PASS}] {name}" + (f" -- {detail}" if detail else ""))

    def fail(self, name: str, detail: str) -> None:
        self.failures += 1
        print(f"[{FAIL}] {name} -- {detail}")


async def check_opus(report: Report) -> None:
    try:
        from tars.opus import Decoder, Encoder

        encoder, decoder = Encoder(16000), Decoder(16000)
        frame = bytes(960 * 2)
        packet = encoder.encode(frame)
        assert len(decoder.decode(packet)) == len(frame)
        report.ok("libopus", f"{len(packet)} byte packet round-tripped")
    except Exception as exc:
        report.fail("libopus", str(exc))


async def check_ffmpeg(report: Report) -> None:
    try:
        # ffmpeg sniffs the input format, so it needs a container, not raw PCM.
        tone = pcm_to_wav(bytes(16000 * 2), 16000)
        chain = VoiceEffects().filter_chain(16000)
        out = await transcode(tone, sample_rate=16000, filter_chain=chain)
        assert out, "ffmpeg produced nothing"
        report.ok("ffmpeg + voice FX", f"{len(out)} bytes out, chain: {chain}")
    except Exception as exc:
        report.fail("ffmpeg + voice FX", str(exc))


async def check_tts(report: Report, config: Config) -> bytes:
    tts = build_tts(config.tts)
    try:
        started = time.monotonic()
        audio = await tts.synthesize(PHRASE)
        elapsed = time.monotonic() - started
        report.ok(
            f"TTS ({config.tts.provider})",
            f"{len(audio)} bytes in {elapsed:.2f}s",
        )
        return audio
    except Exception as exc:
        report.fail(f"TTS ({config.tts.provider})", str(exc))
        return b""
    finally:
        await tts.aclose()


async def check_asr(report: Report, config: Config, audio: bytes) -> None:
    if not audio:
        report.fail(f"ASR ({config.asr.provider})", "skipped, TTS produced no audio")
        return

    asr = build_asr(config.asr)
    try:
        # Round-trip our own TTS: if ASR reads back what we synthesised, the
        # sample rates, framing and model are all agreeing with each other.
        pcm = await transcode(audio, sample_rate=config.audio.input_sample_rate)

        # The first call pays for loading the model, which the gateway does at
        # startup. Measure the second one -- that is what a turn actually costs.
        cold = time.monotonic()
        await asr.transcribe(pcm, config.audio.input_sample_rate)
        cold = time.monotonic() - cold

        started = time.monotonic()
        transcript = await asr.transcribe(pcm, config.audio.input_sample_rate)
        elapsed = time.monotonic() - started
        text = transcript.text
        print(f"         model load + first pass took {cold:.2f}s")
        print(f"         detected language: {transcript.language or 'unknown'}")

        spoken = len(pcm) / (config.audio.input_sample_rate * 2)
        if not text:
            report.fail(f"ASR ({config.asr.provider})", "returned nothing")
            return
        overlap = {w.strip(".,?!").lower() for w in text.split()} & {
            w.strip(".,?!").lower() for w in PHRASE.split()
        }
        detail = f'{elapsed:.2f}s for {spoken:.1f}s of audio -> "{text}"'
        if len(overlap) >= 4:
            report.ok(f"ASR ({config.asr.provider})", detail)
        else:
            report.fail(
                f"ASR ({config.asr.provider})", f"transcript does not match: {detail}"
            )
    except Exception as exc:
        report.fail(f"ASR ({config.asr.provider})", str(exc))
    finally:
        await asr.aclose()


async def check_llm(report: Report, config: Config) -> None:
    llm = build_llm(config.llm)
    persona = Persona(
        name=config.persona.name,
        humor=config.persona.humor,
        honesty=config.persona.honesty,
    )
    try:
        started = time.monotonic()
        first_token = None
        chunks: list[str] = []
        async for delta in llm.complete(
            [
                {"role": "system", "content": persona.system_prompt()},
                {"role": "user", "content": "TARS, are you there?"},
            ]
        ):
            if first_token is None:
                first_token = time.monotonic() - started
            chunks.append(delta)

        reply = "".join(chunks)
        if not reply.strip():
            report.fail(f"LLM ({config.llm.get('model')})", "empty reply")
            return
        mood, text = split_emotion(reply)
        report.ok(
            f"LLM ({config.llm.get('model')})",
            f"first token {first_token:.2f}s, total "
            f"{time.monotonic() - started:.2f}s",
        )
        print(f"         emotion={mood}  reply={text!r}")
        if not reply.lstrip().startswith("["):
            print("         note: no emotion tag; the face will stay neutral")
    except Exception as exc:
        report.fail(f"LLM ({config.llm.get('model')})", str(exc))
    finally:
        await llm.aclose()


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", default=str(REPO_ROOT / "gateway" / "config.yaml")
    )
    parser.add_argument(
        "--skip-llm", action="store_true", help="when no API key is configured yet"
    )
    args = parser.parse_args()

    try:
        config = Config.load(args.config)
    except ConfigError as exc:
        print(f"[{FAIL}] config -- {exc}")
        print(
            "\nSet it in the environment first, e.g.\n"
            "  export GEMINI_API_KEY=...\n"
            "or, for the service, put it in /etc/tars-gateway.env"
        )
        return 1

    report = Report()

    print(f"config: {args.config}\n")
    await check_opus(report)
    await check_ffmpeg(report)
    audio = await check_tts(report, config)
    await check_asr(report, config, audio)
    if args.skip_llm:
        print(f"[ skip ] LLM ({config.llm.get('model')})")
    else:
        await check_llm(report, config)

    print()
    if report.failures:
        print(f"{report.failures} check(s) failed")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
