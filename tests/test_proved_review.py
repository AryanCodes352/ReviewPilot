import json

from test_context import FixtureSource

from reviewpilot.context.pipeline import build_context
from reviewpilot.context.source import FileChange
from reviewpilot.review.engine import run_review
from reviewpilot.review.fixture import FAKE_COUNTER
from reviewpilot.review.models import Citation, Finding
from reviewpilot.review.provider import FakeProvider, ModelResponse, Usage


def test_critic_cannot_erase_a_line_verified_behavioral_proof():
    path = "src/amount.py"
    before = (
        "def divide(items: int):\n    if items == 0:\n        return 0\n    return 12 // items\n"
    )
    after = "def divide(items: int):\n    return 10 // items\n"
    source = FixtureSource(
        {path: before}, {path: after}, [[FileChange(path, path, derive_patch=True)]]
    )
    context = build_context(source, counter=FAKE_COUNTER)
    pure = run_review(context, FakeProvider(), mode="deterministic", counter=FAKE_COUNTER)
    (proof,) = pure.findings
    assert not pure.metrics
    assert "ZeroDivisionError" in proof.finding.consequence
    assert proof.verified_evidence[1].quote == "return 0"
    rejected = {
        "candidate": 1,
        "decision": "unsupported",
        "reason": "Test not run",
        "evidence": [],
        "severity": 6,
        "confidence": 10,
    }

    def script():
        return FakeProvider(
            ModelResponse(json.dumps({"findings": [proof.finding.model_dump()]}), Usage(1, 1)),
            ModelResponse(json.dumps({"verdicts": [rejected]}), Usage(1, 1)),
        )

    llm = run_review(context, script(), mode="llm", counter=FAKE_COUNTER)
    hybrid = run_review(context, script(), mode="hybrid", counter=FAKE_COUNTER)
    assert not llm.findings and llm.rejected == {"unsupported": 1}
    assert hybrid.findings == pure.findings and hybrid.rejected == {"unsupported": 1}


def test_exception_route_guard_rejects_a_contradiction_before_critique():
    path = "src/measure.py"
    original = (
        "def measure(value):\n    try:\n        return len(value)\n"
        "    except (AttributeError, TypeError):\n        return value.fallback\n"
    )
    narrowed = original.replace("(AttributeError, TypeError)", "TypeError")
    for before, after, consequence in (
        (original, narrowed, "TypeError is raised instead of returning a value."),
        (narrowed, original, "Head returns None instead of trying fallback."),
    ):
        source = FixtureSource(
            {path: before}, {path: after}, [[FileChange(path, path, derive_patch=True)]]
        )
        context = build_context(source, counter=FAKE_COUNTER)
        (target,) = context.targets
        claim = Finding(
            category="wrong_result",
            title="Exception handling changed",
            trigger="len(value) raises AttributeError",
            code_path="Call through measure",
            consequence=consequence,
            regression_test="Call with a length operation that raises",
            anchor=Citation(
                evidence_id=target.definition, line=4, quote=after.splitlines()[3].strip()
            ),
            evidence=[
                Citation(
                    evidence_id=target.base_definition, line=4, quote=before.splitlines()[3].strip()
                )
            ],
            severity=7,
            confidence=9,
        )
        provider = FakeProvider(
            ModelResponse(json.dumps({"findings": [claim.model_dump()]}), Usage(1, 1))
        )
        report = run_review(context, provider, mode="hybrid", counter=FAKE_COUNTER)
        assert len(provider.requests) == 1
        assert not report.findings and report.rejected == {"contradicts_verified_route": 1}
