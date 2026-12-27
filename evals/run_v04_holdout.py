"""Compare pipelines on the frozen historical holdout without rerunning attempted cases."""

import argparse
import json
import os
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from historical import REPORT, REPOSITORIES
from run_cart_evaluation import PacedQuota
from run_v02_holdout import ExactPair
from trace_cart import TraceProvider

from reviewpilot.context.budget import offline_counter
from reviewpilot.context.pipeline import build_context
from reviewpilot.review.engine import run_review
from reviewpilot.review.groq import GroqFreeProvider
from reviewpilot.review.provider import GROQ_FREE_MODELS, GROQ_MODEL, FakeProvider
from reviewpilot.review.quota import Limits

HERE = Path(__file__).parent
LOCAL = Path(".local")
MANIFEST = "f6ee92fee22ad2186b3ba8e4bf961921424d533da51a14515ba4717c5fcf574e"
BACKPRESSURE = {
    "daily_quota",
    "minute_quota",
    "provider_quota",
    "provider_cooldown",
    "rate_limited",
    "quota_exhausted",
    "model_slot_busy",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("deterministic", "llm", "hybrid"), required=True)
    parser.add_argument("--model", choices=sorted(GROQ_FREE_MODELS), default=GROQ_MODEL)
    parser.add_argument("--confirm-free-and-approved", action="store_true")
    parser.add_argument("--tokens-day", type=int, default=70_000)
    args = parser.parse_args()
    text = (HERE / "v04_holdout.json").read_text(encoding="utf-8")
    if sha256(text.encode("utf-8")).hexdigest() != MANIFEST:
        parser.error("The frozen holdout manifest changed")
    counter = offline_counter()
    if counter.unit != "o200k_harmony":
        parser.error("Set the local GPT-OSS tokenizer vocabulary")
    hosted = args.mode != "deterministic"
    provider, quota = FakeProvider(), None
    if hosted:
        if not args.confirm_free_and_approved:
            parser.error(
                "Hosted evaluation requires verified Free quota and approved public sources"
            )
        key = os.environ.get("GROQ_API_KEY") or (LOCAL / "groq-api-key.txt").read_text().strip()
        provider = GroqFreeProvider(key, verified_free_account=True, model=args.model)
        provider.verify_model()
        quota = PacedQuota(LOCAL / "groq-quota.sqlite3", Limits(tokens_day=args.tokens_day))
    output = LOCAL / f"v04-holdout-{args.mode}.jsonl"
    saved = (
        [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
        if output.exists()
        else []
    )
    if any(row["model"] != (args.model if hosted else None) for row in saved):
        parser.error("This holdout arm is locked to its first model")
    attempted = {row["case"] for row in saved}
    for label, repository, fix, _oracle in json.loads(text):
        repo, _license = REPOSITORIES[repository]
        for buggy in (True, False):
            case = f"{label}-{'bug' if buggy else 'control'}"
            if case in attempted:
                continue
            start = perf_counter()
            base, head = (fix, fix + "^") if buggy else (fix + "^", fix)
            source = ExactPair(LOCAL / "historical" / repo, base, head)
            with source.open_blobs():
                context = build_context(source, counter=counter)
            trace = TraceProvider(provider)
            report = run_review(
                context,
                trace,
                quota=quota,
                counter=counter,
                mode=args.mode,
                approved_public_source=hosted,
                pilot_protocol=True,
            )
            if not report.metrics and report.reason in BACKPRESSURE:
                raise SystemExit(f"Paused before dispatch: {report.reason}")
            row = dict(
                case=case,
                buggy=buggy,
                model=args.model if hosted else None,
                pyright=context.pyright,
                elapsed_ms=round((perf_counter() - start) * 1000),
                report=REPORT.dump_python(report, mode="json"),
                trace=trace.trace,
            )
            with output.open("a", encoding="utf-8") as file:
                file.write(json.dumps(row) + "\n")
                file.flush()
                os.fsync(file.fileno())
            print(case, report.status, report.reason, len(report.findings), flush=True)
            if report.reason in BACKPRESSURE:
                raise SystemExit(f"Paused after preserving the attempted case: {report.reason}")


if __name__ == "__main__":
    main()
