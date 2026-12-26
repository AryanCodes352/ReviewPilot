"""Evaluate the reviewed behavior of six synthetic cases on the verified Groq Free account."""

import argparse
import json
import time
from hashlib import sha256
from pathlib import Path

from pydantic import TypeAdapter
from trace_cart import TraceProvider, live_provider

from reviewpilot.context.budget import offline_counter
from reviewpilot.context.pipeline import build_context
from reviewpilot.context.source import Blob, FileChange
from reviewpilot.review.engine import Report, run_review
from reviewpilot.review.fixture import CartFixture
from reviewpilot.review.quota import Limits, Quota, QuotaError

SOURCE_PATH = "src/sample/value.py"
MANIFEST_DIGEST = "946671b4cdc3b41a4dd50a7ddaf34038d6dc3b75f095c2328304a01b1b2813e6"


class SyntheticSource:
    def __init__(self, fixture):
        self.merge_base = fixture["id"] + "-base"
        self.head = fixture["id"] + "-head"
        self.blobs = {}
        self.trees = {}
        for revision, side in ((self.merge_base, "base"), (self.head, "head")):
            tree = {}
            for path, key in (
                (SOURCE_PATH, side),
                ("src/sample/consumer.py", "caller"),
                ("tests/test_consumer.py", "test"),
            ):
                blob = fixture[key].encode()
                digest = sha256(blob).hexdigest()
                self.blobs[digest] = blob
                tree[path] = Blob(digest, len(blob))
            self.trees[revision] = tree

    def tree(self, revision):
        return self.trees[revision]

    def read_blob(self, sha):
        return self.blobs[sha]

    def changed_pages(self):
        yield (FileChange(SOURCE_PATH, SOURCE_PATH, derive_patch=True),)


class PacedQuota(Quota):
    """Wait for short reservations before sending; never retry a dispatched request."""

    def reserve(self, request):
        deadline = time.monotonic() + 70
        while True:
            try:
                return super().reserve(request)
            except QuotaError as error:
                if (
                    str(error) not in {"minute_quota", "provider_quota"}
                    or time.monotonic() >= deadline
                ):
                    raise
                time.sleep(3)


def summarize(rows):
    complete = [row for row in rows if row["status"] == "reviewed"]
    tp = sum(row["caught"] for row in complete)
    bugs = sum(row["buggy"] for row in complete)
    fp = sum(row["unexpected_findings"] for row in complete)
    clean_fp = sum(not row["buggy"] and bool(row["unexpected_findings"]) for row in complete)
    clean = len(complete) - bugs
    tn = clean - clean_fp
    return {
        "cases": len(rows),
        "completed": len(complete),
        "buggy_completed": bugs,
        "caught": tp,
        "missed": bugs - tp,
        "clean_completed": clean,
        "clean_false_positive_cases": clean_fp,
        "unexpected_findings": fp,
        "case_accuracy": (tp + tn) / len(complete) if complete else None,
        "precision_by_expected_anchor": tp / (tp + fp) if tp + fp else None,
        "bug_catch_rate": tp / bugs if bugs else None,
        "input_tokens": sum(row["input_tokens"] for row in rows),
        "output_tokens": sum(row["output_tokens"] for row in rows),
        "elapsed_model_ms": sum(row["model_ms"] for row in rows),
        "cost_inr": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-free-and-approved", required=True, action="store_true")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--pilot-protocol", action="store_true")
    parser.add_argument("--tokens-day", type=int, default=70_000)
    args = parser.parse_args()
    counter = offline_counter()
    if counter.unit != "o200k_harmony":
        parser.error("Set TIKTOKEN_ENCODINGS_BASE to the local vocabulary directory")
    manifest = Path(__file__).with_name("cart_cases.json")
    manifest_bytes = manifest.read_text(encoding="utf-8").encode()
    digest = sha256(manifest_bytes).hexdigest()
    if digest != MANIFEST_DIGEST:
        parser.error("Only the pinned synthetic evaluation manifest can be sent")
    cases = json.loads(manifest_bytes)
    provider = TraceProvider(live_provider())
    quota = PacedQuota(Path(".local/groq-quota.sqlite3"), Limits(tokens_day=args.tokens_day))
    adapter = TypeAdapter(Report)
    rows = []
    for case in cases:
        original = case.get("original", False)
        source = (
            CartFixture(Path("tests/fixtures/cart_context.json"))
            if original
            else SyntheticSource(case)
        )
        context = build_context(source, counter=counter)
        provider.trace.clear()
        report = run_review(
            context,
            provider,
            quota=quota,
            counter=counter,
            approved_public_source=True,
            pilot_protocol=args.pilot_protocol,
        )
        expected_path = "src/shop/cart.py" if original else SOURCE_PATH
        expected_line = case["expected_line"]
        match_count = sum(
            item.location.side == "RIGHT"
            and item.location.path == expected_path
            and item.location.line == expected_line
            for item in report.findings
        )
        rows.append(
            {
                "case": case["id"],
                "buggy": expected_line is not None,
                "caught": bool(match_count),
                "unexpected_findings": len(report.findings) - bool(match_count),
                "status": report.status,
                "input_tokens": report.input_tokens,
                "output_tokens": report.output_tokens,
                "model_ms": sum(metric.latency_ms for metric in report.metrics),
                "report": adapter.dump_python(report, mode="json"),
                "trace": list(provider.trace),
            }
        )
        result = {
            "protocol": "pilot-4" if args.pilot_protocol else "frozen-3",
            "manifest_sha256": digest,
            "summary": summarize(rows),
            "cases": rows,
        }
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(
            f"{case['id']}: {report.status}, caught={bool(match_count)}, "
            f"unexpected_findings={rows[-1]['unexpected_findings']}",
            flush=True,
        )
    print(json.dumps(result["summary"], indent=2), flush=True)


if __name__ == "__main__":
    main()
