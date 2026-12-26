import json
import os
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal

Revision = Literal["base", "head"]


@dataclass(frozen=True)
class Evidence:
    id: str
    revision: Revision
    path: str
    start: int
    end: int
    focus: int
    lines: tuple[str, ...]
    budget_path: str | None = None

    def render(self) -> str:
        header = f"{self.id} {self.revision} {json.dumps(self.path)} L{self.start}-L{self.end}"
        return header + "\n" + "\n".join(self.lines)


@dataclass(frozen=True)
class Stage:
    input_limit: int
    completion_limit: int
    overhead: int
    margin: int
    evidence_tokens: int
    file_tokens: dict[str, int]
    evidence: tuple[Evidence, ...]
    reduced: tuple[str, ...]
    omitted: tuple[str, ...]

    def render(self) -> str:
        return "\n\n".join(item.render() for item in self.evidence)


@dataclass(frozen=True)
class Budget:
    unit: str
    review: Stage
    critique: Stage
    per_file_limit: int = 1200


@dataclass(frozen=True)
class TokenCounter:
    unit: str
    count: Callable[[str], int]


def offline_counter() -> TokenCounter:
    if "TIKTOKEN_ENCODINGS_BASE" not in os.environ:
        return TokenCounter("utf8_byte_upper_bound", lambda text: len(text.encode("utf-8")))
    from openai_harmony import HarmonyEncodingName, load_harmony_encoding

    encoding = load_harmony_encoding(HarmonyEncodingName.HARMONY_GPT_OSS)
    return TokenCounter(
        "o200k_harmony",
        lambda text: len(encoding.encode(text, allowed_special=set(), disallowed_special=())),
    )


def _window(item: Evidence, width: int) -> Evidence:
    start = max(item.start, min(item.focus - width // 2, item.end - width + 1))
    end = start + width - 1
    return Evidence(
        item.id,
        item.revision,
        item.path,
        start,
        end,
        item.focus,
        item.lines[start - item.start : end - item.start + 1],
        item.budget_path,
    )


def _pack(
    evidence: tuple[Evidence, ...],
    count: Callable[[str], int],
    input_limit: int,
    overhead: int,
    margin: int,
    file_limits: Callable[[str], int],
) -> Stage:
    selected = []
    reduced = []
    omitted = []
    file_tokens: Counter[str] = Counter()
    rendered = ""
    available = input_limit - overhead - margin
    for item in evidence:
        path = item.budget_path or item.path
        width = len(item.lines)
        while width:
            window = _window(item, width)
            source_tokens = count("\n".join(window.lines))
            combined = "\n\n".join(filter(None, [rendered, window.render()]))
            if (
                source_tokens + file_tokens[path] <= file_limits(path)
                and count(combined) <= available
            ):
                selected.append(window)
                file_tokens[path] += source_tokens
                rendered = combined
                if width < len(item.lines):
                    reduced.append(item.id)
                break
            width //= 2
        if not width:
            omitted.append(item.id)
    return Stage(
        input_limit,
        1000,
        overhead,
        margin,
        count(rendered),
        dict(sorted(file_tokens.items())),
        tuple(selected),
        tuple(reduced),
        tuple(omitted),
    )


def pack_evidence(
    evidence: Iterable[Evidence],
    counter: TokenCounter,
    *,
    review_overhead: int = 300,
    critique_overhead: int = 300,
    margin: int = 100,
) -> Budget:
    if (
        min(review_overhead, critique_overhead, margin) < 0
        or review_overhead + margin > 3000
        or critique_overhead + margin > 2000
    ):
        raise ValueError("Invalid prompt or safety reservation")
    items = tuple(evidence)
    review = _pack(items, counter.count, 3000, review_overhead, margin, lambda _path: 600)
    critique = _pack(
        items,
        counter.count,
        2000,
        critique_overhead,
        margin,
        lambda path: 1200 - review.file_tokens.get(path, 0),
    )
    return Budget(counter.unit, review, critique)
