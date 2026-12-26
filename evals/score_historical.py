"""Score recorded runs against claim-level adjudication without using a model."""

import argparse
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median

from historical import ARMS, frozen_manifest


def percentiles(values):
    if not values:
        return None
    ordered = sorted(values)
    return {"p50": median(ordered), "p95": ordered[math.ceil(0.95 * len(ordered)) - 1]}


def ratio(successes, total):
    if not total:
        return {"count": [successes, total], "rate": None, "wilson95": None}
    z = 1.959963984540054
    rate = successes / total
    scale = 1 + z * z / total
    center = (rate + z * z / (2 * total)) / scale
    width = z * math.sqrt(rate * (1 - rate) / total + z * z / (4 * total * total)) / scale
    return {
        "count": [successes, total],
        "rate": rate,
        "wilson95": [max(0, center - width), min(1, center + width)],
    }


def score(cases, checkpoint, grades):
    known = {case["id"]: case for case in cases}
    adjudicated = {(grade["case"], grade["arm"], grade["finding"]): grade for grade in grades}
    if len(adjudicated) != len(grades):
        raise ValueError("Duplicate adjudication")
    consumed = set()
    result = {}
    for arm in ARMS:
        runs = [row for row in checkpoint["runs"] if row["arm"] == arm]
        done = [row for row in runs if row["report"]["status"] == "reviewed"]
        failures = [row for row in runs if row not in done]
        bugs = sum(case["buggy"] for case in cases)
        clean = len(cases) - bugs
        hits = controls_flagged = confirmed = shown = ungraded = abstentions = 0
        for row in done:
            case = known[row["case"]]
            findings = row["report"]["findings"]
            hits_case = flags_case = False
            for index, finding in enumerate(findings, start=1):
                key = (row["case"], arm, index)
                grade = adjudicated.get(key)
                if not grade:
                    ungraded += 1
                    continue
                consumed.add(key)
                label = grade["label"]
                if (
                    label not in {"target", "other_valid", "false_positive", "duplicate"}
                    or not grade["reason"]
                ):
                    raise ValueError("Invalid adjudication")
                if label == "duplicate":
                    earlier = grade.get("same_as")
                    if type(earlier) is not int or not 1 <= earlier < index:
                        raise ValueError(
                            "Duplicate claim must refer to an earlier claim in this run"
                        )
                    continue
                shown += 1
                if label == "target":
                    if not case["buggy"] or finding["location"] not in case["locations"]:
                        raise ValueError(
                            f"Target adjudication outside the evidence locations: {row['case']}"
                        )
                    hits_case = True
                if label == "false_positive":
                    flags_case = True
                else:
                    confirmed += 1
            hits += hits_case
            controls_flagged += not case["buggy"] and flags_case
            abstentions += case["buggy"] and not findings
        if ungraded:
            raise ValueError(f"{arm}: {ungraded} shown claims are ungraded")
        metrics = [row["report"]["metrics"] for row in runs]
        bug_cases_completed = sum(known[row["case"]]["buggy"] for row in done)
        clean_cases_completed = len(done) - bug_cases_completed
        rejected = Counter()
        for row in runs:
            rejected.update(row["report"].get("rejected", {}))
        result[arm] = {
            "planned": len(cases),
            "completed": len(done),
            "pending": len(cases) - len(runs),
            "failures": [
                {"case": row["case"], "reason": row["report"]["reason"]} for row in failures
            ],
            "bug_abstentions": abstentions,
            "filtered_claims": dict(rejected),
            "precision": ratio(confirmed, shown),
            "case_accuracy_completed": ratio(
                hits + clean_cases_completed - controls_flagged, len(done)
            ),
            "bug_catch_rate_all_eligible": ratio(hits, bugs),
            "clean_false_positive_rate_all_eligible": ratio(controls_flagged, clean),
            "bug_catch_rate_completed": ratio(hits, bug_cases_completed),
            "clean_false_positive_rate_completed": ratio(controls_flagged, clean_cases_completed),
            "bug_cases_completed": bug_cases_completed,
            "clean_cases_completed": clean_cases_completed,
            "provider_ms_per_attempted_case": percentiles(
                [sum(metric["latency_ms"] for metric in group) for group in metrics if group]
            ),
            "review_elapsed_ms_including_quota_wait": percentiles(
                [row["report"]["elapsed_ms"] for row in runs]
            ),
            "input_tokens": sum(row["report"]["input_tokens"] for row in runs),
            "output_tokens": sum(row["report"]["output_tokens"] for row in runs),
            "tokens_per_attempted_case": percentiles(
                [
                    row["report"]["input_tokens"] + row["report"]["output_tokens"]
                    for row in runs
                    if row["report"]["metrics"]
                ]
            ),
            "calls_with_unknown_usage": sum(
                metric["input_tokens"] is None for group in metrics for metric in group
            ),
            "cost_inr": sum(row["report"]["cost_inr"] for row in runs),
        }
    if consumed != set(adjudicated):
        raise ValueError("Adjudication contains claims that were not shown")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest", type=Path, default=Path(__file__).with_name("historical_cases.json")
    )
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--grades", type=Path, required=True)
    args = parser.parse_args()
    cases, digest = frozen_manifest(args.manifest)
    runs = json.loads(args.runs.read_text(encoding="utf-8"))
    if runs["config"]["manifest_sha256"] != digest:
        raise ValueError("Run used a different manifest")
    grades = json.loads(args.grades.read_text(encoding="utf-8"))
    print(json.dumps(score(cases, runs, grades), indent=2))


if __name__ == "__main__":
    main()
