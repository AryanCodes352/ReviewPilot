import json
from dataclasses import replace
from pathlib import Path

import pytest

from reviewpilot.context.pipeline import build_context
from reviewpilot.review.engine import run_review
from reviewpilot.review.fixture import FAKE_COUNTER, CartFixture, fake_fixture_provider
from reviewpilot.review.models import ReviewOutput, wire_schema
from reviewpilot.review.pilot import citation_schema, expand_citations
from reviewpilot.review.provider import FakeProvider


def test_pilot_citations_are_derived_only_from_sent_rows():
    schema = citation_schema(wire_schema(ReviewOutput))
    assert schema["$defs"]["Citation"]["required"] == ["evidence_id", "line"]
    user = json.dumps({"evidence": [{"id": "E1", "lines": [[24, "    return None"]]}]})
    verdict = {"verdicts": [{"evidence": [{"evidence_id": "E1", "line": 24}]}]}
    repaired = json.loads(expand_citations(json.dumps(verdict), user))
    assert repaired["verdicts"][0]["evidence"][0]["quote"] == "return None"
    verdict["verdicts"][0]["evidence"][0]["line"] = 1
    with pytest.raises(KeyError):
        expand_citations(json.dumps(verdict), user)


def test_pilot_keeps_the_exact_anchor_and_critique_gate():
    context = build_context(
        CartFixture(Path(__file__).parent / "fixtures" / "cart_context.json"), counter=FAKE_COUNTER
    )
    responses = []
    for response in fake_fixture_provider().responses:
        raw = json.loads(response.output)
        for item in raw.get("findings", raw.get("verdicts", [])):
            for citation in [*item["evidence"], *([item["anchor"]] if "anchor" in item else [])]:
                del citation["quote"]
        responses.append(replace(response, output=json.dumps(raw)))
    report = run_review(
        context,
        FakeProvider(*responses),
        counter=FAKE_COUNTER,
        pilot_protocol=True,
    )
    assert len(report.findings) == 1
    assert report.findings[0].finding.anchor.quote == "return None"
    assert all(metric.prompt_version == "pilot-4" for metric in report.metrics)
