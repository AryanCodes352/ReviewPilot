"""Ground optional repair advice in a deterministic analyzer report."""

import re
from dataclasses import dataclass

from pydantic import Field

from reviewpilot.context.ruff_scan import Diagnostic
from reviewpilot.review.models import Schema, ShortText

MAX_NOTES = 12
MAX_EXPLANATIONS = 3
SANDBOX_RULES = frozenset({"F821", "pyright_reportPossiblyUnboundVariable"})
SANDBOX_AI_RULES = frozenset({"F821"})
UNSAFE_ADVICE = re.compile(
    r"https?://|www\.|@|\bnoqa\b|(?:type|pyright)\s*:\s*ignore|\x60{3}"
    r"|\bdisable (?:the |this )?(?:rule|check)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DiagnosticNote:
    diagnostic: Diagnostic
    explanation: str | None = None
    suggested_fix: str | None = None


class DiagnosticAdvice(Schema):
    id: int
    explanation: ShortText
    suggested_fix: ShortText


class DiagnosticAdviceOutput(Schema):
    notes: list[DiagnosticAdvice] = Field(min_length=1, max_length=MAX_EXPLANATIONS)


def select_diagnostics(context, rules=None):
    by_location = {}
    for diagnostic in sorted(
        context.diagnostics, key=lambda item: (not item.inline, item.path, item.line, item.code)
    ):
        if rules is not None and diagnostic.code not in rules:
            continue
        # A Pyright unbound-variable report and Ruff F823 can refer to the same site.
        duplicate_family = (
            "unbound"
            if diagnostic.code
            in {"F823", "pyright_reportUnboundVariable", "pyright_reportPossiblyUnboundVariable"}
            else diagnostic.code
        )
        by_location.setdefault(
            (diagnostic.path, diagnostic.line, duplicate_family), DiagnosticNote(diagnostic)
        )
    return tuple(by_location.values())
