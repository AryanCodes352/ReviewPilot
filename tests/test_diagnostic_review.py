import pytest
from test_context import FixtureSource

from reviewpilot.context.pipeline import build_context
from reviewpilot.context.source import FileChange
from reviewpilot.review.diagnostics import SANDBOX_AI_RULES
from reviewpilot.review.engine import run_review
from reviewpilot.review.provider import FakeProvider, ModelResponse, Usage

PATH = "calculator.py"


def diagnostic_context(before, after):
    return build_context(
        FixtureSource({PATH: before}, {PATH: after}, [[FileChange(PATH, PATH, derive_patch=True)]])
    )


def test_removed_import_flags_unchanged_calls_in_summary_without_inline_anchor():
    context = diagnostic_context("import sys\n\nsys.exit(0)\n", "sys.exit(0)\n")
    result = run_review(context, FakeProvider(), mode="diagnostics")
    (row,) = result.diagnostic_notes
    assert (row.diagnostic.code, row.diagnostic.quote, row.diagnostic.inline) == (
        "F821",
        "sys.exit(0)",
        False,
    )
    assert not result.findings and not result.metrics


def test_existing_and_shifted_ruff_messages_are_not_republished():
    context = diagnostic_context("x = missing\n", "y = 2\nx = missing\n")
    provider = FakeProvider()
    result = run_review(context, provider, mode="diagnostics_ai")
    assert not result.diagnostic_notes
    assert not provider.requests


@pytest.mark.parametrize(
    ("output", "reason", "advice"),
    [
        (
            '{"notes":[{"id":1,"explanation":"variable is undefined",'
            '"suggested_fix":"Use total instead of tota."}]}',
            None,
            "Use total instead of tota.",
        ),
        (
            '{"notes":[{"id":9,"explanation":"other line","suggested_fix":"Use total."}]}',
            "invalid_diagnostic_advice_ids",
            None,
        ),
        (
            '{"notes":[{"id":1,"explanation":"missing name","suggested_fix":"Add noqa."}]}',
            None,
            None,
        ),
        (
            '{"notes":[{"id":1,"explanation":"missing name","suggested_fix":"Read https://a.test"}]}',
            None,
            None,
        ),
        ('{"notes":[]}', "malformed_output", None),
    ],
)
def test_model_can_only_add_advisory_text(output, reason, advice):
    context = diagnostic_context("total = 42\nresult = total\n", "total = 42\nresult = tota\n")
    only = run_review(context, FakeProvider(), mode="diagnostics")
    provider = FakeProvider(ModelResponse(output, Usage(10, 5)))
    result = run_review(context, provider, mode="diagnostics_ai")
    (row,) = result.diagnostic_notes
    assert row.diagnostic == only.diagnostic_notes[0].diagnostic
    assert row.diagnostic.inline
    assert row.suggested_fix == advice
    assert result.reason == reason
    assert not result.findings


def test_hosted_provider_requires_explicit_public_approval_and_ledger():
    class HostedFake(FakeProvider):
        hosted = True

    provider = HostedFake()
    context = diagnostic_context("x = 1\n", "x = unknown\n")
    report = run_review(context, provider, mode="diagnostics_ai")
    assert report.reason == "hosted_review_unapproved"
    assert not provider.requests


def test_live_policy_keeps_pyright_diagnostic_without_model_repair(monkeypatch):
    from dataclasses import replace

    from reviewpilot.context.ruff_scan import Diagnostic

    context = diagnostic_context("x = 1\n", "x = 2\n")
    diagnostic = Diagnostic("pyright_reportPossiblyUnboundVariable", PATH, 1, "test", "x = 2", True)
    provider = FakeProvider()
    result = run_review(
        replace(context, diagnostics=(diagnostic,)),
        provider,
        mode="diagnostics_ai",
        diagnostic_ai_rules=SANDBOX_AI_RULES,
    )
    assert result.diagnostic_notes[0].diagnostic == diagnostic
    assert result.diagnostic_notes[0].suggested_fix is None
    assert not provider.requests
