"""Evaluate independently labeled scope cases with the unchanged Python reviewer."""

import json
import os
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from statistics import median
from time import perf_counter

from historical import REPORT, REPOSITORIES
from run_v02_holdout import ExactPair

from reviewpilot.context.budget import offline_counter
from reviewpilot.context.pipeline import build_context
from reviewpilot.review.engine import run_review
from reviewpilot.review.provider import FakeProvider

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "evals/frozen_python_scope_cases.json"
LOCK = ROOT / "evals/frozen_python_reviewer.sha256"
OUTPUT = ROOT / ".local/frozen-python-scope-v1.jsonl"
MANIFEST_SHA = "6ef0505460960b5b2ac422a0c16015b2aa8a268c51f3b54df0af0aef619c056e"
LOCK_SHA = "8c103cda2ee90c2e8f7346415277b2642a398b9afa19758dfe7f1b657d4a3e10"


def digest(path):
    # Verify exact bytes, including checkout line endings.
    return sha256(path.read_bytes()).hexdigest()


def freeze():
    if digest(MANIFEST) != MANIFEST_SHA or digest(LOCK) != LOCK_SHA:
        raise SystemExit("Scope metadata differs from the frozen files")
    expected = dict(line.split("  ")[::-1] for line in LOCK.read_text().splitlines())
    actual = {
        path.relative_to(ROOT).as_posix(): digest(path)
        for path in (ROOT / "src/reviewpilot").rglob("*.py")
    }
    if actual != expected:
        raise SystemExit("Reviewer source differs from the frozen files")


def main():
    freeze()
    counter = offline_counter()
    if counter.unit != "o200k_harmony" or not os.environ.get("REVIEWPILOT_PYRIGHT_JS"):
        raise SystemExit("Set the pinned vocabulary and Pyright paths")
    rows = (
        [json.loads(line) for line in OUTPUT.read_text(encoding="utf-8").splitlines()]
        if OUTPUT.is_file()
        else []
    )
    if any(
        row["manifest_sha256"] != MANIFEST_SHA or row["reviewer_sha256"] != LOCK_SHA for row in rows
    ):
        raise SystemExit("Checkpoint does not belong to this frozen run")
    seen = {(row["id"], row["buggy"]) for row in rows}
    provider = FakeProvider()
    for case in json.loads(MANIFEST.read_text(encoding="utf-8")):
        folder, _ = REPOSITORIES[case["repository"]]
        fix = case["fix"]
        repo = ROOT / ".local/historical" / folder
        for buggy in (True, False):
            if (case["id"], buggy) in seen:
                continue
            start = perf_counter()
            base, head = (fix, f"{fix}^") if buggy else (f"{fix}^", fix)
            source = ExactPair(repo, base, head)
            with source.open_blobs():
                context = build_context(source, counter=counter)
            report = run_review(context, provider, mode="python", counter=counter)
            row = {
                "id": case["id"],
                "scope": case["scope"],
                "buggy": buggy,
                "manifest_sha256": MANIFEST_SHA,
                "reviewer_sha256": LOCK_SHA,
                "target_status": next(
                    (
                        item.status
                        for item in context.changes
                        if item.new_path == case["path"] or item.old_path == case["path"]
                    ),
                    None,
                ),
                "pyright": context.pyright,
                "ruff": version("ruff"),
                "elapsed_ms": round((perf_counter() - start) * 1000),
                "report": REPORT.dump_python(report, mode="json"),
            }
            with OUTPUT.open("a", encoding="utf-8") as file:
                file.write(json.dumps(row) + "\n")
                file.flush()
                os.fsync(file.fileno())
            rows.append(row)
            print(
                row["id"],
                "bug" if buggy else "control",
                report.status,
                row["target_status"],
                len(report.findings),
                flush=True,
            )
    freeze()
    for scope in ("in_scope", "out_of_scope"):
        selected = [row for row in rows if row["scope"] == scope]
        print(
            json.dumps(
                {
                    "scope": scope,
                    "comparisons": len(selected),
                    "abstentions": sum(not row["report"]["findings"] for row in selected),
                    "reports": sum(len(row["report"]["findings"]) for row in selected),
                    "flagged_controls": sum(
                        not row["buggy"] and bool(row["report"]["findings"]) for row in selected
                    ),
                    "median_ms": round(median(row["elapsed_ms"] for row in selected))
                    if selected
                    else None,
                    "input_tokens": sum(row["report"]["input_tokens"] for row in selected),
                    "output_tokens": sum(row["report"]["output_tokens"] for row in selected),
                }
            )
        )


if __name__ == "__main__":
    main()
