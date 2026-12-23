"""Try a real AI model on ordinary Persian requests and count the wrong choices.

No tool runs and no shop data is used: only the sentences of tests/fixtures/assistant_sentences.txt are sent,
one request each, with the assistant's own instructions and tools. The key is read from the environment.

    ASSISTANT_EVAL_KEY=... python scripts/assistant_eval.py --provider claude --model MODEL_NAME

Exit status is non-zero when any sentence is answered with the wrong tool or the wrong values.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SENTENCES = ROOT / "tests" / "fixtures" / "assistant_sentences.txt"
KEY_VARIABLE = "ASSISTANT_EVAL_KEY"
PARALLEL_REQUESTS = 4
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services.assistant_model_check import ModelCase, judge  # noqa: E402 - needs the path above
from app.services.assistant_prompt import SYSTEM_PROMPT  # noqa: E402 - needs the path above
from app.services.assistant_providers import (  # noqa: E402 - needs the path above
    PRESETS, ModelTarget, ProviderError, Turn, build_target, complete,
)
from app.services.assistant_tools import TOOL_SPECS  # noqa: E402 - needs the path above


def _value(text: str) -> str | int:
    return int(text) if text.isascii() and text.isdigit() else text


def read_cases(path: Path = SENTENCES) -> list[ModelCase]:
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        text, tools, values = (part.strip() for part in line.split("|"))
        pairs = (pair.split("=", 1) for pair in values.split(";") if pair)
        names = tuple(name.strip() for name in tools.split(",") if name.strip())
        cases.append(ModelCase(text, names, {name: _value(value) for name, value in pairs}))
    return cases


async def _try(target: ModelTarget, case: ModelCase, slots: asyncio.Semaphore) -> str:
    """Empty when the choice was right, else what went wrong."""
    async with slots:
        try:
            step = await complete(target, SYSTEM_PROMPT, [Turn(user_text=case.text)], TOOL_SPECS)
        except ProviderError as exc:
            return str(exc)
    result = judge(case, step)
    if result.right_tool and result.right_values:
        return ""
    return "; ".join(f"{call.name} {call.arguments}" for call in step.calls) or f"text: {step.text[:80]}"


async def _run(target: ModelTarget) -> int:
    cases = read_cases()
    slots = asyncio.Semaphore(PARALLEL_REQUESTS)
    problems = await asyncio.gather(*(_try(target, case, slots) for case in cases))
    wrong = [(case, problem) for case, problem in zip(cases, problems, strict=True) if problem]
    for case, problem in wrong:
        print(f"WRONG  {case.text}\n       {problem}")
    print(f"{len(cases) - len(wrong)} of {len(cases)} right")
    return 1 if wrong else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--provider", required=True, choices=[preset.key for preset in PRESETS])
    parser.add_argument("--model", required=True)
    parser.add_argument("--base-url", default="", help="only with --provider custom")
    options = parser.parse_args()
    key = os.environ.get(KEY_VARIABLE, "")
    if not key:
        parser.error(f"set {KEY_VARIABLE} to the API key")
    return asyncio.run(_run(build_target(options.provider, options.model, key, custom_url=options.base_url)))


if __name__ == "__main__":
    raise SystemExit(main())
