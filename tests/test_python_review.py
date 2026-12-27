import pytest
from test_context import FixtureSource

from reviewpilot.context.pipeline import build_context
from reviewpilot.context.source import FileChange
from reviewpilot.review.engine import run_review
from reviewpilot.review.provider import FakeProvider, ModelResponse, Usage

PATH = "amount.py"
BASE = "def amount(x):\n    return 3\n"
CALLER = (
    "from amount import amount as get_amount\n\ndef checkout():\n    return get_amount(0) + 1\n"
)


def context(head, caller=CALLER, base=BASE):
    return build_context(
        FixtureSource(
            {PATH: base, "checkout.py": caller},
            {PATH: head, "checkout.py": caller},
            [[FileChange(PATH, PATH, derive_patch=True)]],
        )
    )


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (BASE.replace("3", "None"), "None return"),
        (BASE.replace("3", "'three'"), "return type"),
        (BASE.replace("(x)", "(x, y)"), "signature"),
    ],
)
def test_scoped_findings_have_a_base_and_caller_witness(head, expected):
    ctx = context(head)
    report = run_review(ctx, FakeProvider(), mode="python")
    (item,) = report.findings
    assert expected in item.finding.title
    assert "Base returned 4" in item.finding.consequence
    assert item.finding.regression_test == "assert checkout() == 4"
    assert len(item.verified_evidence) == 3
    assert item.suggested_fix
    assert not report.metrics


@pytest.mark.parametrize(
    "caller",
    [
        CALLER.replace("get_amount(0) + 1", "get_amount(0)"),
        CALLER.replace("    return get_amount(0) + 1", "    return (get_amount(0) or 0) + 1"),
        CALLER.replace("    return", "    get_amount = lambda x: 0\n    return"),
        "class Base:\n    def checkout(self):\n        return self.amount(0) + 1\n",
    ],
)
def test_abstains_when_call_is_guarded_rebound_or_dispatched(caller):
    provider = FakeProvider()
    report = run_review(context(BASE.replace("3", "None"), caller), provider, mode="python_ai")
    assert not report.findings and not provider.requests
    assert not report.deterministic
    assert report.summary.startswith("Abstained")


def test_signature_with_unreachable_yield_is_not_treated_as_a_normal_return():
    base = BASE + "    if False:\n        yield 1\n"
    report = run_review(
        context(base.replace("(x)", "(x, y)"), base=base), FakeProvider(), mode="python"
    )
    assert not report.findings


def test_proved_invalid_input_and_matching_clean_control():
    base = "def amount(x: int):\n    if x == 0:\n        return 0\n    return 12 // x\n"
    head = "def amount(x: int):\n    return 10 // x\n"
    report = run_review(context(head, base=base), FakeProvider(), mode="python")
    assert "ZeroDivisionError" in report.findings[0].finding.consequence
    assert not run_review(context(base, base=head), FakeProvider(), mode="python").findings


@pytest.mark.parametrize("output", ['{"lead":"impact"}', '{"lead":"invent a failure"}'])
def test_model_cannot_change_finding_or_remedy(output):
    ctx = context(BASE.replace("3", "None"))
    dry = run_review(ctx, FakeProvider(), mode="python")
    live = run_review(ctx, FakeProvider(ModelResponse(output, Usage(8, 3))), mode="python_ai")
    assert live.findings[0].finding == dry.findings[0].finding
    assert live.findings[0].suggested_fix == dry.findings[0].suggested_fix
    if "impact" in output:
        assert live.findings[0].explanation_lead == "impact"
    else:
        assert live.reason == "malformed_output"
