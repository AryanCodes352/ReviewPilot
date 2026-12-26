import json
import sys
from pathlib import Path

sys.path.insert(0, "evals")
from historical import BatchSource
from pydantic import TypeAdapter
from run_cart_evaluation import PacedQuota
from trace_cart import TraceProvider, live_provider

from reviewpilot.context.budget import offline_counter
from reviewpilot.context.pipeline import build_context
from reviewpilot.review.engine import Report, run_review
from reviewpilot.review.quota import Limits

rows = json.loads(Path("evals/historical_pilot.json").read_text())
chosen = ["pluggy-53eeddf", "pluggy-3d5417a", "pluggy-4d6b10d"]
provider = TraceProvider(live_provider())
quota = PacedQuota(Path(".local/groq-quota.sqlite3"), Limits(tokens_day=175000))
counter = offline_counter()
out = json.loads(Path(".local/m5-new-historical-pilot.json").read_text())
for ident in chosen:
    if any(item["case"]["id"] == ident for item in out):
        continue
    c = next(x for x in rows if x["id"] == ident)
    s = BatchSource(Path(".local/historical") / c["repo"], c["base"], c["head"])
    with s.open_blobs():
        ctx = build_context(s, counter=counter, max_files=65)
    provider.trace.clear()
    r = run_review(
        ctx,
        provider,
        quota=quota,
        counter=counter,
        approved_public_source=True,
        pilot_protocol=True,
    )
    out.append(
        {
            "case": c,
            "report": TypeAdapter(Report).dump_python(r, mode="json"),
            "trace": list(provider.trace),
        }
    )
    Path(".local/m5-new-historical-pilot.json").write_text(json.dumps(out, indent=2))
    print(ident, r.status, r.reason, len(r.findings), flush=True)
