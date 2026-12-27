"""Measure diagnostic coverage against audited public upstream patch pairs."""

import argparse
import json
import os
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import perf_counter

from historical import REPORT, REPOSITORIES
from run_cart_evaluation import PacedQuota
from run_v02_holdout import ExactPair
from run_v04_holdout import BACKPRESSURE
from trace_cart import TraceProvider, live_provider

from reviewpilot.context.budget import offline_counter
from reviewpilot.context.pipeline import build_context
from reviewpilot.review.diagnostics import SANDBOX_RULES
from reviewpilot.review.engine import run_review
from reviewpilot.review.provider import FakeProvider
from reviewpilot.review.quota import Limits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--groq-free-and-approved", action="store_true")
    parser.add_argument("--tokens-day", type=int, default=70_000)
    args = parser.parse_args()
    online = args.groq_free_and_approved
    local = Path(".local")
    manifest = Path(__file__).with_name("diagnostic_cases.json").read_text(encoding="utf-8")
    digest = sha256(manifest.encode()).hexdigest()
    counter = offline_counter()
    if counter.unit != "o200k_harmony" or not os.environ.get("REVIEWPILOT_PYRIGHT_JS"):
        parser.error("Set the pinned GPT-OSS vocabulary and Pyright paths")
    provider = live_provider() if online else FakeProvider()
    quota = (
        PacedQuota(local / "groq-quota.sqlite3", Limits(tokens_day=args.tokens_day))
        if online
        else None
    )
    output = local / f"diagnostic-review-{'groq' if online else 'local'}.jsonl"
    rows = (
        [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
        if output.exists()
        else []
    )
    if any(row["manifest"] != digest for row in rows):
        parser.error("Manifest differs from the checkpoint")
    seen = {(row["case"], row["buggy"]) for row in rows}
    # Derive cases from the two exact Git trees without importing any code from them.
    for case in json.loads(manifest):
        if online and case["scope"] != "restricted":
            continue
        folder, _ = REPOSITORIES[case["repository"]]
        for buggy in (True, False):
            if (case["id"], buggy) in seen:
                continue
            start = perf_counter()
            fix = case["fix"]
            base, head = (fix, fix + "^") if buggy else (fix + "^", fix)
            source = ExactPair(local / "historical" / folder, base, head)
            with source.open_blobs():
                context = build_context(source, counter=counter)
            trace = TraceProvider(provider)
            report = run_review(
                context,
                trace,
                counter=counter,
                quota=quota,
                approved_public_source=online,
                mode="diagnostics_ai" if online else "diagnostics",
                diagnostic_rules=SANDBOX_RULES if case["scope"] == "restricted" else None,
            )
            if report.reason in BACKPRESSURE and not report.metrics:
                raise SystemExit(f"Paused before inference: {report.reason}")
            matching = sum(
                buggy
                and note.diagnostic.code == case.get("rule")
                and note.diagnostic.path == case["path"]
                and case.get("quote", "") in note.diagnostic.quote
                for note in report.diagnostic_notes
            )
            row = dict(
                case=case["id"],
                scope=case["scope"],
                buggy=buggy,
                manifest=digest,
                matched=matching,
                elapsed_ms=round((perf_counter() - start) * 1000),
                report=REPORT.dump_python(report, mode="json"),
                trace=trace.trace,
            )
            with output.open("a", encoding="utf-8") as file:
                file.write(json.dumps(row) + "\n")
                file.flush()
                os.fsync(file.fileno())
            rows.append(row)
            print(
                row["case"],
                buggy,
                matching,
                len(report.diagnostic_notes),
                report.reason,
                flush=True,
            )
            if report.reason in BACKPRESSURE:
                raise SystemExit(f"Paused after saving the attempted case: {report.reason}")
    scoped = [row for row in rows if row["scope"] == "restricted"]
    print(
        json.dumps(
            {
                "comparisons": len(scoped),
                "recall": [
                    sum(row["matched"] > 0 for row in scoped),
                    sum(row["buggy"] for row in scoped),
                ],
                "precision": [
                    sum(row["matched"] for row in scoped),
                    sum(len(row["report"]["diagnostic_notes"]) for row in scoped),
                ],
                "flagged_controls": [
                    sum(
                        not row["buggy"] and bool(row["report"]["diagnostic_notes"])
                        for row in scoped
                    ),
                    sum(not row["buggy"] for row in scoped),
                ],
                "median_ms": round(median(row["elapsed_ms"] for row in scoped)),
                "inputs": sum(row["report"]["input_tokens"] for row in scoped),
                "outputs": sum(row["report"]["output_tokens"] for row in scoped),
            }
        )
    )


if __name__ == "__main__":
    main()
