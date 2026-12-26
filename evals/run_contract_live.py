import json
import sys
from pathlib import Path

sys.path.insert(0, "evals")
from pydantic import TypeAdapter
from run_cart_evaluation import PacedQuota, SyntheticSource
from trace_cart import TraceProvider, live_provider

from reviewpilot.context.budget import offline_counter
from reviewpilot.context.pipeline import build_context
from reviewpilot.review.engine import Report, run_review
from reviewpilot.review.quota import Limits

cases = json.loads(Path("evals/contract_cases.json").read_text())
out = []
provider = TraceProvider(live_provider())
counter = offline_counter()
quota = PacedQuota(Path(".local/groq-quota.sqlite3"), Limits(tokens_day=175000))
for case in cases:
    ctx = build_context(SyntheticSource(case), counter=counter)
    provider.trace.clear()
    report = run_review(
        ctx,
        provider,
        quota=quota,
        counter=counter,
        approved_public_source=True,
        pilot_protocol=True,
    )
    out.append(
        {
            "case": case["id"],
            "buggy": case["buggy"],
            "report": TypeAdapter(Report).dump_python(report, mode="json"),
            "trace": list(provider.trace),
        }
    )
    Path(".local/contract-live.json").write_text(json.dumps(out, indent=2))
    print(case["id"], report.status, report.reason, len(report.findings), flush=True)
