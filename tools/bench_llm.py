#!/usr/bin/env python3
"""Measure time-to-first-token across models and reasoning settings.

For a voice assistant, first-token latency is the number that matters: it is
dead air between the person finishing and TARS starting. Total tokens per
second barely registers once speech is streamed sentence by sentence.

Gemini's newer flash models think before answering unless told not to, which
is exactly the wrong trade for dialogue.

    python tools/bench_llm.py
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

from tars.config import Config  # noqa: E402
from tars.persona import Persona, split_emotion  # noqa: E402
from tars.providers.llm_openai import OpenAICompatibleLLM  # noqa: E402

PROMPT = "TARS, how much humour do you have left?"


async def measure(llm: OpenAICompatibleLLM, persona: Persona) -> tuple[float, float, str]:
    started = time.monotonic()
    first = None
    chunks: list[str] = []
    async for delta in llm.complete(
        [
            {"role": "system", "content": persona.system_prompt()},
            {"role": "user", "content": PROMPT},
        ]
    ):
        if first is None:
            first = time.monotonic() - started
        chunks.append(delta)
    return first or 0.0, time.monotonic() - started, "".join(chunks)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(REPO_ROOT / "gateway" / "config.yaml"))
    parser.add_argument("--models", default="gemini-3.6-flash,gemini-flash-latest")
    parser.add_argument(
        "--efforts",
        default="none,low,default",
        help="reasoning_effort values; 'default' sends the field at all",
    )
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument(
        "--base-url",
        default=None,
        help="override the endpoint, e.g. https://api.groq.com/openai/v1",
    )
    parser.add_argument(
        "--api-key-env",
        default=None,
        help="environment variable holding the key for --base-url",
    )
    args = parser.parse_args()

    config = Config.load(args.config)
    base_url = args.base_url or config.llm.require("base_url")
    api_key = (
        os.environ.get(args.api_key_env)
        if args.api_key_env
        else config.llm.get("api_key")
    )
    if args.api_key_env and not api_key:
        print(f"{args.api_key_env} is not set in the environment")
        return 1
    persona = Persona(
        name=config.persona.name,
        humor=config.persona.humor,
        honesty=config.persona.honesty,
    )

    print(f'prompt: "{PROMPT}"\n')
    print(f"{'model':<22}{'effort':<10}{'first tok':>10}{'total':>8}   reply")
    print("-" * 100)

    for model in (m.strip() for m in args.models.split(",")):
        for effort in (e.strip() for e in args.efforts.split(",")):
            extra = None if effort == "default" else {"reasoning_effort": effort}
            best_first = best_total = None
            reply = ""
            error = None
            for _ in range(args.runs):
                llm = OpenAICompatibleLLM(
                    base_url=base_url,
                    model=model,
                    api_key=api_key,
                    temperature=config.llm.get("temperature", 0.8),
                    max_tokens=config.llm.get("max_tokens", 400),
                    extra_params=extra,
                    retries=0,
                )
                try:
                    first, total, text = await measure(llm, persona)
                except Exception as exc:
                    error = str(exc).split("\n")[0][:70]
                    break
                finally:
                    await llm.aclose()
                if best_first is None or first < best_first:
                    best_first, best_total, reply = first, total, text

            if error:
                print(f"{model:<22}{effort:<10}{'--':>10}{'--':>8}   {error}")
                continue
            _, spoken = split_emotion(reply)
            print(
                f"{model:<22}{effort:<10}{best_first:>10.2f}{best_total:>8.2f}"
                f"   {spoken[:58]}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
