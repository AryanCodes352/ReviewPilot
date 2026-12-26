"""Replay pinned historical changes in two read-only review arms."""

import argparse
import json
import os
import subprocess
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from pydantic import TypeAdapter
from run_cart_evaluation import PacedQuota
from trace_cart import live_provider

from reviewpilot.context.budget import Evidence, offline_counter, pack_evidence
from reviewpilot.context.git_source import GitSource
from reviewpilot.context.pipeline import Target, build_context
from reviewpilot.context.source import SourceError
from reviewpilot.review.engine import CRITIQUE, MIN_CONFIDENCE, REVIEW, Report, run_review
from reviewpilot.review.models import CritiqueOutput, ReviewOutput, wire_schema
from reviewpilot.review.provider import GROQ_MODEL
from reviewpilot.review.quota import Limits

REPOSITORIES = {
    "pallets/click": ("click", "BSD-3-Clause"),
    "python-attrs/attrs": ("attrs", "MIT"),
    "pytest-dev/pluggy": ("pluggy", "MIT"),
}
ARMS = ("diff_only", "context")
REPORT = TypeAdapter(Report)
BACKPRESSURE = {"daily_quota", "minute_quota", "provider_quota", "provider_cooldown"}


class BatchSource(GitSource):
    @contextmanager
    def open_blobs(self):
        env = os.environ | {"GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1"}
        with subprocess.Popen(
            ["git", "-C", str(self.repository), "cat-file", "--batch"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        ) as proc:
            self.blobs = proc
            try:
                yield
            finally:
                proc.stdin.close()

    def read_blob(self, sha):
        self.blobs.stdin.write(sha.encode("ascii") + b"\n")
        self.blobs.stdin.flush()
        fields = self.blobs.stdout.readline().split()
        if len(fields) != 3 or fields[0] != sha.encode() or fields[1] != b"blob":
            raise SourceError("missing_blob")
        size = int(fields[2])
        data = self.blobs.stdout.read(size)
        if len(data) != size or self.blobs.stdout.read(1) != b"\n":
            raise SourceError("truncated_blob")
        return data


def diff_only(context, counter):
    """Keep verified hunk excerpts and anchors. Drop the AST, caller, and test context."""
    evidence, targets = [], []
    for changed in context.changes:
        if changed.status != "reviewed" or not changed.patch:
            continue
        for hunk in changed.patch.hunks:
            refs = {}
            anchors = {}
            for revision, col, kind, path in (
                ("head", "new", "added", changed.new_path),
                ("base", "old", "removed", changed.old_path),
            ):
                mapped = [
                    (getattr(row, col), row.text)
                    for row in hunk.lines
                    if getattr(row, col) is not None
                ]
                touched = tuple(getattr(row, col) for row in hunk.lines if row.kind == kind)
                anchors[revision] = touched
                if mapped and path:
                    identifier = f"E{len(evidence) + 1}"
                    refs[revision] = identifier
                    evidence.append(
                        Evidence(
                            identifier,
                            revision,
                            path,
                            mapped[0][0],
                            mapped[-1][0],
                            touched[0] if touched else mapped[0][0],
                            tuple(line for _, line in mapped),
                        )
                    )
            if anchors["head"] or anchors["base"]:
                revision = "head" if "head" in refs else "base"
                targets.append(
                    Target(
                        "<module>",
                        changed.new_path or changed.old_path,
                        revision,
                        anchors["head"],
                        anchors["base"],
                        refs.get(revision),
                        refs.get("base"),
                        (),
                        None,
                        (),
                    )
                )
    return replace(context, targets=tuple(targets), budget=pack_evidence(evidence, counter))


def frozen_manifest(path):
    raw = path.read_text(encoding="utf-8")
    cases = json.loads(raw)
    if len(cases) != 24 or sum(case["buggy"] for case in cases) != 12:
        raise ValueError("Expected twelve historical cases and twelve controls")
    if len({case["id"] for case in cases}) != len(cases):
        raise ValueError("Duplicate case ID")
    if len({(case["repo"], case["head"]) for case in cases}) != len(cases):
        raise ValueError("Duplicate historical comparison")
    if {case["repo"] for case in cases} != REPOSITORIES.keys():
        raise ValueError("Unapproved public repository")
    return cases, sha256(raw.encode()).hexdigest()


def prepare(case, checkout, counter):
    directory, license_id = REPOSITORIES[case["repo"]]
    if case["license"] != license_id:
        raise ValueError("Case license differs from the approved repository license")
    repository = checkout / directory
    source = BatchSource(repository, case["base"], case["head"])
    if source.head != case["head"] or source.merge_base != case["base"]:
        raise ValueError("Case refs must equal the frozen parent and historical head")
    parent = subprocess.check_output(
        ["git", "-C", str(repository), "rev-parse", f"{case['head']}^"],
        text=True,
    ).strip()
    if parent != case["base"]:
        raise ValueError("A case must review its actual historical commit against its parent")
    with source.open_blobs():
        context = build_context(source, counter=counter, max_files=65)
    if not context.targets:
        raise ValueError(f"Case {case['id']} has no verified Python change to benchmark")
    return context


def prompt_hash():
    value = json.dumps(
        [REVIEW, CRITIQUE, wire_schema(ReviewOutput), wire_schema(CritiqueOutput), MIN_CONFIDENCE],
        sort_keys=True,
    )
    return sha256(value.encode()).hexdigest()


def save(path, checkpoint):
    pending = path.with_suffix(path.suffix + ".pending")
    pending.write_text(json.dumps(checkpoint, indent=2) + "\n", encoding="utf-8")
    pending.replace(path)


def run(args):
    cases, manifest_hash = frozen_manifest(args.manifest)
    config = {
        "manifest_sha256": manifest_hash,
        "prompt_sha256": prompt_hash(),
        "model": GROQ_MODEL,
        "confidence_threshold": MIN_CONFIDENCE,
        "review_input": 3000,
        "critique_input": 2000,
        "completion_per_stage": 1000,
    }
    checkpoint = {"config": config, "runs": [], "deferred": []}
    if args.output.exists():
        checkpoint = json.loads(args.output.read_text(encoding="utf-8"))
        if checkpoint["config"] != config:
            raise ValueError("Checkpoint has different cases, model, or prompts")
    completed = {(row["case"], row["arm"]) for row in checkpoint["runs"]}
    counter = offline_counter()
    if counter.unit != "o200k_harmony":
        raise ValueError("Set TIKTOKEN_ENCODINGS_BASE to the locally installed vocabulary")
    quota = PacedQuota(Path(".local/groq-quota.sqlite3"), Limits(tokens_day=args.tokens_day))
    provider = live_provider()
    for index, case in enumerate(cases):
        if all((case["id"], arm) in completed for arm in ARMS):
            continue
        started = time.perf_counter()
        contextual = prepare(case, args.checkout, counter)
        context_latency = time.perf_counter() - started
        started = time.perf_counter()
        baseline = diff_only(contextual, counter)
        baseline_latency = time.perf_counter() - started
        order = ARMS if index % 2 == 0 else ARMS[::-1]
        for arm in order:
            if (case["id"], arm) in completed:
                continue
            context = baseline if arm == "diff_only" else contextual
            timestamp = datetime.now(UTC).isoformat()
            report = run_review(
                context,
                provider,
                quota=quota,
                counter=counter,
                approved_public_source=True,
            )
            if not report.metrics and report.reason in BACKPRESSURE:
                checkpoint["deferred"].append(
                    {"case": case["id"], "arm": arm, "at": timestamp, "reason": report.reason}
                )
                save(args.output, checkpoint)
                print(f"Paused after {len(checkpoint['runs'])} runs: {report.reason}", flush=True)
                return 75
            checkpoint["runs"].append(
                {
                    "case": case["id"],
                    "arm": arm,
                    "started_at": timestamp,
                    "shared_context_preparation_ms": round(context_latency * 1000),
                    "diff_projection_ms": round(baseline_latency * 1000)
                    if arm == "diff_only"
                    else 0,
                    "report": REPORT.dump_python(report, mode="json"),
                }
            )
            save(args.output, checkpoint)
            print(
                f"{len(checkpoint['runs'])}/48 {case['id']} {arm}: "
                f"{report.status}, {len(report.findings)} findings, "
                f"{report.input_tokens + report.output_tokens} tokens",
                flush=True,
            )
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-approved-free", required=True, action="store_true")
    parser.add_argument(
        "--manifest", type=Path, default=Path(__file__).with_name("historical_cases.json")
    )
    parser.add_argument("--checkout", type=Path, default=Path(".local/historical"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tokens-day", type=int, default=70_000)
    args = parser.parse_args()
    if not os.environ.get("GROQ_API_KEY") and not Path(".local/groq-api-key.txt").is_file():
        parser.error("A local Groq Free credential is required")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
