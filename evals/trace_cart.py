"""Capture the structured exchanges for the explicitly approved synthetic cart sample."""

import argparse
import json
import os
from pathlib import Path

from pydantic import TypeAdapter

from reviewpilot.context.budget import offline_counter
from reviewpilot.context.pipeline import build_context
from reviewpilot.review.engine import Report, run_review
from reviewpilot.review.fixture import CartFixture
from reviewpilot.review.groq import GroqFreeProvider
from reviewpilot.review.quota import Quota


class TraceProvider:
    def __init__(self, provider):
        self.provider = provider
        self.name, self.model, self.hosted = provider.name, provider.model, provider.hosted
        self.trace = []

    def complete(self, request):
        entry = {"stage": request.stage, "payload": json.loads(request.user)}
        self.trace.append(entry)
        response = self.provider.complete(request)
        entry["rate_limits"] = {
            key: value for key, value in response.headers.items() if key.startswith("x-ratelimit-")
        }
        try:
            entry["result"] = json.loads(response.output)
        except ValueError:
            entry["result"] = "invalid_json"
        return response


def live_provider():
    key = os.environ.get("GROQ_API_KEY", "")
    if not key:
        key = Path(".local/groq-api-key.txt").read_text(encoding="utf-8").strip()
    provider = GroqFreeProvider(key, verified_free_account=True)
    provider.verify_model()
    return provider


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-free-and-approved", required=True, action="store_true")
    args = parser.parse_args()
    counter = offline_counter()
    if counter.unit != "o200k_harmony":
        parser.error("Set TIKTOKEN_ENCODINGS_BASE to the local vocabulary directory")
    provider = TraceProvider(live_provider())
    context = build_context(CartFixture(Path("tests/fixtures/cart_context.json")), counter=counter)
    report = run_review(
        context,
        provider,
        quota=Quota(Path(".local/groq-quota.sqlite3")),
        counter=counter,
        approved_public_source=args.confirm_free_and_approved,
    )
    result = TypeAdapter(Report).dump_python(report, mode="json")
    result["trace"] = provider.trace
    print(json.dumps(result, indent=2))
    if report.status != "reviewed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
