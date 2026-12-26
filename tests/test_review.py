import json
from dataclasses import replace
from pathlib import Path

import pytest
from test_context import FixtureSource

from reviewpilot.context.budget import TokenCounter
from reviewpilot.context.pipeline import build_context
from reviewpilot.context.source import FileChange
from reviewpilot.review.checks import ImportRule, check_context
from reviewpilot.review.engine import run_review
from reviewpilot.review.fixture import FAKE_COUNTER, CartFixture, fake_fixture_provider
from reviewpilot.review.groq import GroqFreeProvider
from reviewpilot.review.models import ReviewOutput, wire_schema
from reviewpilot.review.provider import (
    FakeProvider,
    ModelRequest,
    ModelResponse,
    ProviderError,
    Usage,
)
from reviewpilot.review.quota import Limits, Quota, QuotaError

CART = Path(__file__).parent / "fixtures" / "cart_context.json"


@pytest.fixture
def context():
    return build_context(CartFixture(CART), counter=FAKE_COUNTER)


def scripted():
    review, critique = fake_fixture_provider().responses
    return json.loads(review.output)["findings"][0], json.loads(critique.output)["verdicts"][0]


def response(**items):
    return ModelResponse(json.dumps(items), Usage(700, 100))


def run(context, provider, **kwargs):
    return run_review(context, provider, counter=FAKE_COUNTER, **kwargs)


def test_fake_preview_confirms_cart_regression_and_records_usage(context):
    provider = fake_fixture_provider()
    report = run(context, provider)
    assert report.status == "reviewed"
    assert report.risk == 7 and report.partial_coverage
    (finding,) = report.findings
    assert (finding.location.path, finding.location.line, finding.location.side) == (
        "src/shop/cart.py",
        3,
        "RIGHT",
    )
    assert len(finding.verified_evidence) == 2
    assert report.input_tokens == 1870 and report.output_tokens == 250 and report.cost_inr == 0
    assert [metric.stage for metric in report.metrics] == ["review", "critique"]
    assert all(metric.latency_ms >= 0 and metric.status == "ok" for metric in report.metrics)
    assert provider.requests[0].input_reservation <= 3000
    assert provider.requests[1].input_reservation <= 2000
    assert {request.output_limit for request in provider.requests} == {1000}
    assert {"explicit_returns_changed"} <= {note.code for note in report.deterministic}


def test_both_stages_send_absolute_call_lines_and_the_resolved_alias_chain(context):
    provider = fake_fixture_provider()
    assert run(context, provider).findings
    for request in provider.requests:
        payload = json.loads(request.user)
        excerpts = {row["id"]: row for row in payload["evidence"]}
        (target,) = payload["targets"]
        assert target["definitions"] == {"head": "E1", "base": "E2"}
        checkout = next(link for link in target["calls"] if link["caller"] == "E3")
        test = next(link for link in target["calls"] if link["caller"] == "E5")
        assert (checkout["line"], checkout["callee"]) == (4, "E1")
        assert excerpts["E3"]["lines"][-1] == [4, "    return subtotal(items) + shipping"]
        assert excerpts[checkout["binding"]]["lines"] == [
            [1, "from .cart import cart_total as subtotal"],
        ]
        assert (test["line"], test["callee"]) == (4, "E3")
        assert excerpts[test["binding"]]["lines"] == [
            [1, "from shop.checkout import checkout_total"],
        ]


def test_excerpt_relative_quotes_do_not_bypass_absolute_location_validation(context):
    finding, _ = scripted()
    finding["evidence"][0]["line"] = 2
    result = run(context, FakeProvider(response(findings=[finding])))
    assert result.rejected == {"invalid_evidence": 1}


def test_repeated_anchor_does_not_discard_three_valid_supporting_rows(context):
    finding, verdict = scripted()
    finding["evidence"].extend(
        [
            finding["anchor"],
            {"evidence_id": "E2", "line": 3, "quote": "return 0"},
            {"evidence_id": "E5", "line": 4, "quote": "assert checkout_total([], 5) == 5"},
        ]
    )
    report = run(context, FakeProvider(response(findings=[finding]), response(verdicts=[verdict])))
    (accepted,) = report.findings
    assert len(accepted.finding.evidence) == 3
    assert accepted.finding.anchor not in accepted.finding.evidence


def test_four_distinct_non_anchor_citations_still_fail_the_schema(context):
    finding, _ = scripted()
    finding["evidence"].extend(
        [
            {"evidence_id": "E2", "line": 3, "quote": "return 0"},
            {"evidence_id": "E5", "line": 4, "quote": "assert checkout_total([], 5) == 5"},
            {"evidence_id": "E1", "line": 2, "quote": "if not items:"},
        ]
    )
    assert run(context, FakeProvider(response(findings=[finding]))).reason == "malformed_output"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("line", 400),
        ("quote", "return 500"),
        ("evidence_id", "E900"),
    ],
)
def test_rejects_fabricated_source_and_skips_critique(context, field, value):
    finding, _ = scripted()
    finding["anchor"][field] = value
    provider = FakeProvider(response(findings=[finding]))
    result = run(context, provider)
    assert not result.findings
    assert result.rejected == {"invalid_evidence": 1}
    assert len(provider.requests) == 1


def test_known_context_line_is_not_a_changed_line(context):
    finding, _ = scripted()
    finding["anchor"].update(line=4, quote="return sum(items)")
    assert run(context, FakeProvider(response(findings=[finding]))).rejected == {
        "invalid_evidence": 1
    }


def test_review_rejects_weak_and_duplicate_findings_before_critique(context):
    finding, verdict = scripted()
    provider = FakeProvider(
        response(findings=[finding, dict(finding, confidence=3), dict(finding, confidence=8)]),
        response(verdicts=[verdict]),
    )
    report = run(context, provider)
    assert report.rejected == {"duplicate": 1, "low_review_confidence": 1}
    assert len(report.findings) == 1
    candidates = json.loads(provider.requests[1].user)["candidates"]
    assert len(candidates) == 1 and "quote" not in candidates[0]["anchor"]


@pytest.mark.parametrize("decision", ["pre_existing", "style", "unsupported", "duplicate"])
def test_critic_can_reject_a_structurally_grounded_claim(context, decision):
    finding, verdict = scripted()
    verdict["decision"] = decision
    report = run(context, FakeProvider(response(findings=[finding]), response(verdicts=[verdict])))
    assert report.status == "reviewed" and not report.findings
    assert report.rejected == {decision: 1}


def test_critique_checks_its_own_quotes_and_confidence(context):
    finding, verdict = scripted()
    low = dict(verdict, confidence=6)
    report = run(context, FakeProvider(response(findings=[finding]), response(verdicts=[low])))
    assert report.rejected == {"low_critique_confidence": 1}
    verdict["evidence"][1]["quote"] = "invented"
    report = run(context, FakeProvider(response(findings=[finding]), response(verdicts=[verdict])))
    assert report.rejected == {"invalid_critique_evidence": 1}


@pytest.mark.parametrize("payload", ["not JSON", '{"findings":[],"extra":1}'])
def test_invalid_structured_response_is_incomplete(context, payload):
    report = run(context, FakeProvider(ModelResponse(payload, Usage(800, 60))))
    assert report.status == "incomplete" and report.reason == "malformed_output"
    assert not report.findings and report.metrics[0].output_tokens == 60


def test_no_findings_skips_critique(context):
    report = run(context, FakeProvider(response(findings=[])))
    assert report.summary == "No high-confidence findings" and len(report.metrics) == 1


def test_partial_or_failed_critique_never_releases_uncorroborated_findings(context):
    finding, _ = scripted()
    incomplete = run(context, FakeProvider(response(findings=[finding]), response(verdicts=[])))
    assert incomplete.reason == "incomplete_critique" and not incomplete.findings
    limited = run(
        context,
        FakeProvider(
            response(findings=[finding]),
            ProviderError("rate_limited", {"retry-after": "20"}),
        ),
    )
    assert limited.reason == "rate_limited" and not limited.findings
    assert limited.metrics[-1].input_tokens is None


def test_groq_overrun_is_rejected_even_with_valid_output(context):
    report = run(context, FakeProvider(ModelResponse('{"findings":[]}', Usage(3001, 10))))
    assert report.reason == "provider_reported_budget_overrun"
    assert report.input_tokens == 3001


def test_deterministic_parse_signature_returns_and_declared_policy():
    base = {"service.py": "def result(x):\n    return 0\n"}
    head = {
        "service.py": "import legacy.database\n\ndef result(x, y):\n    return None\n",
        "broken.py": "def invalid(\n",
    }
    files = [
        [
            FileChange("service.py", "service.py", derive_patch=True),
            FileChange(None, "broken.py", derive_patch=True),
        ]
    ]
    context = build_context(FixtureSource(base, head, files), counter=FAKE_COUNTER)
    notes = check_context(context, (ImportRule("service.py", "legacy"),))
    assert {note.code for note in notes} == {
        "signature_changed",
        "syntax_error",
        "explicit_returns_changed",
        "no_test_reference",
        "disallowed_import",
        "unsupported_contract",
    }
    assert (
        next(note for note in notes if note.code == "disallowed_import").detail == "legacy.database"
    )
    assert "head" in next(note for note in notes if note.code == "syntax_error").detail


def test_mechanical_diff_never_calls_provider():
    context = build_context(
        FixtureSource(
            {"a.py": "def f():\n    return 1\n"},
            {"a.py": "def f( ):\n    return 1\n"},
            [[FileChange("a.py", "a.py", derive_patch=True)]],
        ),
        counter=FAKE_COUNTER,
    )
    report = run(context, FakeProvider())
    assert report.coverage == {"mechanical": 1} and not report.metrics


def test_persistent_quota_keeps_single_slot_actual_usage_and_remote_cooldowns(tmp_path):
    now = [1000.0]
    quota_path = tmp_path / "quota.sqlite3"
    limits = Limits(tokens_day=1000)
    quota = Quota(quota_path, limits, clock=lambda: now[0])
    other = Quota(quota_path, limits, clock=lambda: now[0])
    request = ModelRequest("review", "", "", {}, 700, 300)
    reserved = quota.reserve(request)
    with pytest.raises(QuotaError, match="model_slot_busy"):
        other.reserve(request)
    quota.settle(reserved, Usage(500, 100), {})
    with pytest.raises(QuotaError, match="daily_quota"):
        other.reserve(request)
    request = replace(request, input_reservation=100, output_limit=100)
    other.settle(other.reserve(request), None, {"retry-after": "12"}, "rate_limited")
    with pytest.raises(QuotaError, match="provider_cooldown"):
        quota.reserve(request)
    now[0] += 13
    quota.settle(
        quota.reserve(request),
        Usage(30, 10),
        {
            "x-ratelimit-remaining-tokens": "10",
            "x-ratelimit-reset-tokens": "1m3.5s",
        },
    )
    with pytest.raises(QuotaError, match="provider_quota"):
        other.reserve(request)
    now[0] += 64
    assert other.reserve(replace(request, input_reservation=10, output_limit=10))


def test_quota_guards_second_call_without_releasing_a_findings(context, tmp_path):
    quota = Quota(tmp_path / "quota.sqlite3", Limits(requests_day=1))
    provider = fake_fixture_provider()
    report = run(context, provider, quota=quota)
    assert report.reason == "daily_quota"
    assert not report.findings and len(provider.requests) == 1


def test_hosted_provider_requires_approval_quota_and_matching_tokenizer(context, tmp_path):
    provider = fake_fixture_provider()
    provider.hosted = True
    assert run(context, provider).reason == "hosted_review_unapproved"
    quota = Quota(tmp_path / "quota.sqlite3")
    report = run(context, provider, quota=quota, approved_public_source=True)
    assert report.reason == "matching_tokenizer_required"
    assert not provider.requests


def test_likely_secrets_stop_hosted_dispatch(tmp_path):
    key_line = 'api_key = "fixture-sensitive-looking-token"\n'
    context = build_context(
        FixtureSource(
            {},
            {"a.py": key_line},
            [[FileChange(None, "a.py", derive_patch=True)]],
        ),
        counter=FAKE_COUNTER,
    )
    provider = fake_fixture_provider()
    provider.hosted = True
    counter = TokenCounter("o200k_harmony", FAKE_COUNTER.count)
    result = run_review(
        context,
        provider,
        quota=Quota(tmp_path / "quota.sqlite3"),
        counter=counter,
        approved_public_source=True,
    )
    assert result.reason == "likely_secret_in_context"
    assert not provider.requests


def test_groq_adapter_uses_pinned_model_strict_schema_and_no_tools(monkeypatch):
    provider = GroqFreeProvider("fixture-key", verified_free_account=True)
    calls = []

    def transport(method, path, payload=None):
        calls.append((method, path, payload))
        if method == "GET":
            return {"data": [{"id": "openai/gpt-oss-120b", "active": True}]}, {}
        return {
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            "choices": [{"finish_reason": "stop", "message": {"content": '{"findings":[]}'}}],
        }, {}

    monkeypatch.setattr(provider, "_request", transport)
    provider.verify_model()
    request = ModelRequest("review", "system", "data", wire_schema(ReviewOutput), 1000, 1000)
    result = provider.complete(request)
    _, _, payload = calls[1]
    assert payload["model"] == "openai/gpt-oss-120b"
    assert payload["response_format"]["json_schema"]["strict"] is True
    assert payload["max_completion_tokens"] == 1000
    assert payload["service_tier"] == "on_demand"
    assert "tools" not in payload and "fixture-key" not in json.dumps(payload)
    assert result.usage == Usage(100, 20)


def test_tampered_public_fixture_cannot_be_loaded(tmp_path):
    fixture = json.loads(CART.read_text(encoding="utf-8"))
    fixture["head"]["extra.py"] = "print(0)"
    path = tmp_path / "tampered.json"
    path.write_text(json.dumps(fixture), encoding="utf-8")
    with pytest.raises(ValueError, match="pinned public sample"):
        CartFixture(path)
