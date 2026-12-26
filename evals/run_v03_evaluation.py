"""Run v0.3 development comparisons and the locked, disjoint historical holdout."""

import argparse
import json
import os
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from historical import REPORT, REPOSITORIES
from run_cart_evaluation import PacedQuota, SyntheticSource
from run_v02_holdout import ExactPair
from trace_cart import TraceProvider

from reviewpilot.context.budget import offline_counter
from reviewpilot.context.pipeline import build_context
from reviewpilot.review.engine import run_review
from reviewpilot.review.groq import GroqFreeProvider
from reviewpilot.review.provider import GROQ_FREE_MODELS
from reviewpilot.review.quota import Limits

HERE = Path(__file__).parent
LOCAL = Path(".local")
HOLDOUT_DIGEST = "48d00ccb7c3ab28d0d0c03829c9ab40d03edca6ee45f2a8a5f56a980d7ec4ff6"
BACKPRESSURE = {
    "daily_quota",
    "minute_quota",
    "provider_quota",
    "provider_cooldown",
    "quota_exhausted",
    "rate_limited",
    "model_slot_busy",
}


def _dev(counter):
    for row in json.loads((HERE / "cart_cases.json").read_text(encoding="utf-8")):
        if row["id"] in {"stock-missing", "guarded-empty"}:
            yield (
                row["id"],
                row["expected_line"] is not None,
                build_context(SyntheticSource(row), counter=counter),
                [],
            )


def _historical(counter):
    manifest = (HERE / "v03_holdout.json").read_text(encoding="utf-8")
    if sha256(manifest.encode("utf-8")).hexdigest() != HOLDOUT_DIGEST:
        raise ValueError("The holdout manifest changed")
    for row in json.loads(manifest):
        repo, _license = REPOSITORIES[row["repo"]]
        fix = row["control_fix"]
        pairs = [row.get("bug", (fix, fix + "^")), (fix + "^", fix)]
        for index, (base, head) in enumerate(pairs):
            source = ExactPair(LOCAL / "historical" / repo, base, head)
            with source.open_blobs():
                context = build_context(source, counter=counter)
            anchors = []
            for change in context.changes:
                if change.new_path != row["path"] or not change.patch:
                    continue
                for hunk in change.patch.hunks:
                    for line in hunk.lines:
                        if any(marker in line.text for marker in row["markers"]):
                            if line.kind == "added":
                                anchors.append((row["path"], "RIGHT", line.new))
                            elif line.kind == "removed":
                                anchors.append((row["path"], "LEFT", line.old))
            if index == 0 and not anchors:
                raise ValueError(f"No pre-registered changed anchor for {row['id']}")
            yield f"{row['id']}-{'bug' if index == 0 else 'control'}", index == 0, context, anchors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=["development", "holdout"])
    parser.add_argument("--model", choices=sorted(GROQ_FREE_MODELS), required=True)
    parser.add_argument("--confirm-free-and-approved", required=True, action="store_true")
    parser.add_argument("--tokens-day", type=int, default=70_000)
    args = parser.parse_args()
    if args.dataset == "holdout" and not os.environ.get("REVIEWPILOT_PYRIGHT_JS"):
        parser.error("Use the pinned Pyright runtime for the holdout")
    counter = offline_counter()
    if counter.unit != "o200k_harmony":
        parser.error("The local GPT-OSS vocabulary is required")
    output = LOCAL / f"v03-{args.dataset}.jsonl"
    seen = set()
    if output.exists():
        for raw in output.read_text(encoding="utf-8").splitlines():
            row = json.loads(raw)
            if args.dataset == "holdout" and row["model"] != args.model:
                parser.error("Holdout is locked to the previously selected model")
            seen.add((row["model"], row["case"]))
    key = os.environ.get("GROQ_API_KEY") or (LOCAL / "groq-api-key.txt").read_text().strip()
    provider = GroqFreeProvider(key, verified_free_account=True, model=args.model)
    provider.verify_model()
    quota = PacedQuota(LOCAL / "groq-quota.sqlite3", Limits(tokens_day=args.tokens_day))
    cases = _dev(counter) if args.dataset == "development" else _historical(counter)
    for case, buggy, context, anchors in cases:
        if (args.model, case) in seen:
            continue
        trace = TraceProvider(provider)
        started = perf_counter()
        report = run_review(
            context,
            trace,
            quota=quota,
            counter=counter,
            approved_public_source=True,
            pilot_protocol=True,
        )
        if not report.metrics and report.reason in BACKPRESSURE:
            raise SystemExit(f"Paused without dispatch: {report.reason}")
        row = {
            "case": case,
            "model": provider.model,
            "buggy": buggy,
            "anchors": anchors,
            "pyright": context.pyright,
            "elapsed_ms": round((perf_counter() - started) * 1000),
            "report": REPORT.dump_python(report, mode="json"),
            "trace": trace.trace,
        }
        with output.open("a", encoding="utf-8") as file:
            file.write(json.dumps(row) + "\n")
            file.flush()
            os.fsync(file.fileno())
        print(case, report.status, report.reason, len(report.findings), flush=True)
        if report.reason in BACKPRESSURE:
            raise SystemExit(f"Paused after recording the attempted case: {report.reason}")


if __name__ == "__main__":
    main()
