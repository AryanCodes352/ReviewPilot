"""Checkpoint a scoped Python comparison without importing code under review."""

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
from reviewpilot.context.source import Blob, FileChange
from reviewpilot.review.engine import run_review
from reviewpilot.review.provider import FakeProvider
from reviewpilot.review.quota import Limits

LOCAL = Path(".local")
HOLDOUT = Path(__file__).with_name("python_holdout.json")


class DevelopmentSource:
    merge_base, head = "base", "head"

    def __init__(self, before, after, caller):
        self.blobs = {}
        self.trees = {}
        for revision, source in (("base", before), ("head", after)):
            self.trees[revision] = {}
            for path, content in {"amount.py": source, "invoice.py": caller}.items():
                data = content.encode()
                digest = sha256(data).hexdigest()
                self.blobs[digest] = data
                self.trees[revision][path] = Blob(digest, len(data))

    def tree(self, revision):
        return self.trees[revision]

    def read_blob(self, digest):
        return self.blobs[digest]

    def changed_pages(self):
        yield (FileChange("amount.py", "amount.py", derive_patch=True),)


def development():
    base = "def amount(quantity):\n    return 7\n"
    caller = "from amount import amount\n\ndef invoice():\n    return amount(0) + 4\n"
    for label, head, marker, terms in (
        ("none", base.replace("7", "None"), "return None", ["none", "typeerror"]),
        ("type", base.replace("7", "'seven'"), "return 'seven'", ["typeerror"]),
        ("signature", base.replace("(quantity)", "(quantity, rate)"), "def amount", ["argument"]),
    ):
        for buggy in (True, False):
            before, after = (base, head) if buggy else (head, base)
            yield label, buggy, "amount.py", marker, terms, DevelopmentSource(before, after, caller)


def holdout(entries):
    for entry in entries:
        folder, _ = REPOSITORIES[entry["repository"]]
        fix = entry["fix"]
        for buggy in (True, False):
            before, after = (fix, fix + "^") if buggy else (fix + "^", fix)
            yield (
                entry["id"],
                buggy,
                entry["path"],
                entry["marker"],
                entry["terms"],
                ExactPair(LOCAL / "historical" / folder, before, after),
            )


def summarize(rows):
    hits = sum(row["caught"] for row in rows)
    metrics = [item for row in rows for item in row["report"]["metrics"]]
    return dict(
        cases=len(rows),
        incomplete=sum(row["report"]["status"] != "reviewed" for row in rows),
        precision=[hits, sum(len(row["report"]["findings"]) for row in rows)],
        recall=[hits, sum(row["buggy"] for row in rows)],
        false_findings=sum(len(row["report"]["findings"]) - row["caught"] for row in rows),
        clean_flagged=[
            sum(not row["buggy"] and bool(row["report"]["findings"]) for row in rows),
            sum(not row["buggy"] for row in rows),
        ],
        abstained=sum(not row["report"]["findings"] for row in rows),
        median_ms=round(median(row["elapsed_ms"] for row in rows)) if rows else None,
        tokens_in=sum(row["report"]["input_tokens"] for row in rows),
        tokens_out=sum(row["report"]["output_tokens"] for row in rows),
        malformed=[sum(item["status"] == "malformed_output" for item in metrics), len(metrics)],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=("dev", "holdout"))
    parser.add_argument("mode", choices=("python", "llm", "python_ai"))
    parser.add_argument("--confirm-free-and-approved", action="store_true")
    parser.add_argument("--tokens-day", type=int, default=70_000)
    args = parser.parse_args()
    counter = offline_counter()
    hosted = args.mode != "python"
    if hosted and (not args.confirm_free_and_approved or counter.unit != "o200k_harmony"):
        parser.error("Use verified Groq Free, approved public data and the pinned tokenizer")
    manifest = HOLDOUT.read_text(encoding="utf-8")
    digest = sha256(manifest.encode()).hexdigest()
    cases = development() if args.dataset == "dev" else holdout(json.loads(manifest))
    output = LOCAL / f"python-review-{args.dataset}-{args.mode}.jsonl"
    rows = (
        [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
        if output.is_file()
        else []
    )
    if any(row["manifest"] != digest for row in rows):
        parser.error("The manifest changed after checkpointing")
    attempted = {row["case"] for row in rows}
    provider = live_provider() if hosted else FakeProvider()
    quota = (
        PacedQuota(LOCAL / "groq-quota.sqlite3", Limits(tokens_day=args.tokens_day))
        if hosted
        else None
    )
    for label, buggy, path, marker, terms, source in cases:
        case = label + ("-bug" if buggy else "-control")
        if case in attempted:
            continue
        start = perf_counter()
        if isinstance(source, ExactPair):
            with source.open_blobs():
                context = build_context(source, counter=counter)
        else:
            context = build_context(source, counter=counter)
        trace = TraceProvider(provider)
        report = run_review(
            context,
            trace,
            counter=counter,
            quota=quota,
            mode=args.mode,
            approved_public_source=hosted,
            pilot_protocol=True,
        )
        if report.reason in BACKPRESSURE and not report.metrics:
            raise SystemExit(f"Paused before dispatch: {report.reason}")

        # Use the anchor/path and consequence jointly. Holdout hits still require manual review.
        def matches(item):
            claim = item.finding
            explanation = (claim.title + " " + claim.code_path + " " + claim.consequence).lower()
            return (
                item.location.path == path
                and marker in claim.anchor.quote
                and all(term in explanation for term in terms)
            )

        row = dict(
            case=case,
            buggy=buggy,
            manifest=digest,
            caught=int(buggy and any(matches(item) for item in report.findings)),
            elapsed_ms=round((perf_counter() - start) * 1000),
            report=REPORT.dump_python(report, mode="json"),
            trace=trace.trace,
        )
        with output.open("a", encoding="utf-8") as file:
            file.write(json.dumps(row) + "\n")
            file.flush()
            os.fsync(file.fileno())
        rows.append(row)
        print(case, report.reason, len(report.findings), flush=True)
        if report.reason in BACKPRESSURE:
            raise SystemExit(f"Paused after checkpointing: {report.reason}")
    print(json.dumps(summarize(rows)))


if __name__ == "__main__":
    main()
