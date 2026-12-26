"""Replay held-out public bug fixes in forward and deliberately reversed directions."""

import argparse
import json
import os
from pathlib import Path
from time import perf_counter

from historical import REPORT, REPOSITORIES, BatchSource
from run_cart_evaluation import PacedQuota
from trace_cart import TraceProvider, live_provider

from reviewpilot.context.budget import offline_counter
from reviewpilot.context.pipeline import build_context
from reviewpilot.review.engine import run_review
from reviewpilot.review.provider import FakeProvider, ModelResponse, Usage
from reviewpilot.review.quota import Limits

MANIFEST = Path(__file__).with_name("v02_holdout.json")


class ExactPair(BatchSource):
    def __init__(self, path, before, after):
        super().__init__(path, before, after)
        self.merge_base = self.base


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--confirm-free-and-approved", action="store_true")
    modes.add_argument("--static-only", action="store_true")
    parser.add_argument("--tokens-day", type=int, default=70_000)
    args = parser.parse_args()
    output_path = Path(
        ".local/v02-static-holdout.jsonl" if args.static_only else ".local/v02-holdout.jsonl"
    )
    counter = offline_counter()
    if counter.unit != "o200k_harmony":
        parser.error("The local GPT-OSS vocabulary is required")
    entries = json.loads(MANIFEST.read_text(encoding="utf-8"))
    saved = (
        [json.loads(line) for line in output_path.read_text().splitlines()]
        if output_path.exists()
        else []
    )
    attempted = {row["case"] for row in saved}
    provider = None if args.static_only else live_provider()
    quota = (
        None
        if args.static_only
        else PacedQuota(Path(".local/groq-quota.sqlite3"), Limits(tokens_day=args.tokens_day))
    )
    for entry in entries:
        folder, _license = REPOSITORIES[entry["repository"]]
        fix = entry["fix"]
        for reverse in (True, False):
            name = entry["id"] + ("-bug" if reverse else "-control")
            if name in attempted:
                continue
            before, after = (fix, fix + "^") if reverse else (fix + "^", fix)
            start = perf_counter()
            source = ExactPair(Path(".local/historical") / folder, before, after)
            with source.open_blobs():
                context = build_context(source, counter=counter)
            anchors = sorted(
                {
                    line.new
                    for change in context.changes
                    if change.new_path == entry["target"] and change.patch
                    for hunk in change.patch.hunks
                    for line in hunk.lines
                    if line.kind == "added" and entry["marker"] in line.text
                }
            )
            if reverse and not anchors:
                raise SystemExit(f"No verified target line for {name}")
            trace = TraceProvider(
                provider or FakeProvider(ModelResponse('{"findings":[]}', Usage(0, 0)))
            )
            report = run_review(
                context, trace, counter=counter, quota=quota, approved_public_source=True
            )
            row = dict(
                case=name,
                buggy=reverse,
                target=entry["target"],
                anchors=anchors,
                wall_ms=round((perf_counter() - start) * 1000),
                report=REPORT.dump_python(report, mode="json"),
                trace=trace.trace,
            )
            if not report.metrics and report.reason in {
                "daily_quota",
                "minute_quota",
                "provider_quota",
                "provider_cooldown",
            }:
                raise SystemExit(f"Paused before dispatch: {report.reason}")
            with output_path.open("a", encoding="utf-8") as output:
                output.write(json.dumps(row) + "\n")
                output.flush()
                os.fsync(output.fileno())
            print(name, report.status, report.reason, len(report.findings), flush=True)
            if report.reason in {"rate_limited", "quota_exhausted", "daily_quota"}:
                raise SystemExit(f"Paused after recording actual attempt: {report.reason}")


if __name__ == "__main__":
    main()
