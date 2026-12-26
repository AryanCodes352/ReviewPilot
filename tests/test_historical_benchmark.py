import importlib
from pathlib import Path

from reviewpilot.context.pipeline import build_context
from reviewpilot.review.fixture import FAKE_COUNTER, CartFixture

EVALS = Path(__file__).parent.parent / "evals"


def test_diff_baseline_contains_only_verified_changed_hunks(monkeypatch):
    monkeypatch.syspath_prepend(str(EVALS))
    mod = importlib.import_module("historical")
    fixture = CartFixture(Path(__file__).parent / "fixtures" / "cart_context.json")
    full = build_context(fixture, counter=FAKE_COUNTER)
    diff = mod.diff_only(full, FAKE_COUNTER)
    assert {item.path for item in diff.budget.review.evidence} == {"src/shop/cart.py"}
    assert diff.budget.review.input_limit == full.budget.review.input_limit
    assert diff.budget.critique.completion_limit == full.budget.critique.completion_limit
    assert all(
        not target.calls and not target.callers and not target.test for target in diff.targets
    )
    assert diff.targets[0].changed_lines == (3,)


def test_manifest_and_metric_denominators_include_missing_cases(monkeypatch):
    monkeypatch.syspath_prepend(str(EVALS))
    module = importlib.import_module("score_historical")
    cases, _ = module.frozen_manifest(EVALS / "historical_cases.json")
    case = next(item for item in cases if item["buggy"])
    report = {
        "status": "reviewed",
        "findings": [{"location": case["locations"][0]}],
        "metrics": [],
        "elapsed_ms": 10,
        "input_tokens": 50,
        "output_tokens": 12,
        "cost_inr": 0,
    }
    run = {"case": case["id"], "arm": "context", "report": report}
    grade = {
        "case": case["id"],
        "arm": "context",
        "finding": 1,
        "label": "target",
        "reason": "Verified target claim",
    }
    result = module.score(cases, {"runs": [run]}, [grade])
    assert result["context"]["precision"]["count"] == [1, 1]
    assert result["context"]["bug_catch_rate_all_eligible"]["count"] == [1, 12]
    assert result["context"]["pending"] == 23
    assert result["diff_only"]["precision"]["rate"] is None
