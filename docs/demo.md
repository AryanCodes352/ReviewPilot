# Sandbox demo

[Open the demo pull request](https://github.com/AryanCodes352/reviewpilot-sandbox/pull/1). The synthetic change makes `cart_total([])` return `None`. A caller uses the total in arithmetic and would raise `TypeError` on an empty cart.

1. Open the App’s inline review to see the changed line and the one-click `return 0` suggestion. [Inline review](https://github.com/AryanCodes352/reviewpilot-sandbox/pull/1#discussion_r5053644029)
2. Open the App’s PR-level summary to see the review outcome and scope. The `review` command updates the same summary. [Sticky summary](https://github.com/AryanCodes352/reviewpilot-sandbox/pull/1#issuecomment-8060499483)
3. Read the App’s thread replies for the explanation and proposed correction. [Explain](https://github.com/AryanCodes352/reviewpilot-sandbox/pull/1#discussion_r5053675124) · [Fix](https://github.com/AryanCodes352/reviewpilot-sandbox/pull/1#discussion_r5053676040)

The posted review used a scripted provider. Real GitHub webhook redeliveries were verified separately and produced one durable job. [Evaluation report](evaluation.md)

## Reproduce the scoped reviewer

Run the signed-webhook integration test with the local scratch database setup
from the README. It sends the signed event twice, runs the PostgreSQL worker,
and asserts a single inline comment with the verified caller and suggested fix.
The GitHub transport in this test is simulated.

```powershell
uv run pytest tests/test_worker.py -k signed_python_review
uv run python evals/run_python_review.py dev python
```

To exercise the real Groq Free adapter on the synthetic development cases,
use the pinned tokenizer and the approved Free account. The runner checkpoints
each case and reports returned tokens. [Evaluation and setup](python-evaluation.md)

```powershell
uv run python evals/run_python_review.py dev python_ai --confirm-free-and-approved
```

For a GitHub demonstration after review, use the explicitly approved public
sandbox and local PostgreSQL. Put these two files in the base of a sandbox PR.
In the head, change only `return 3` to `return None`. The exact declaration and
literal-call wrapper exercise the verifier's narrow import and arithmetic path.

```python
# amount.py
def amount(quantity):
    return 3
```

```python
# checkout.py
from amount import amount

def checkout():
    return amount(0) + 1
```

Check the installation and pinned PR without writes by omitting `--publish`.
After publication is approved, run the worker once with the approved PR number.
Register an explicit public allowlist entry in the scratch database first.
Add `--groq-free` only when Free status, quota, tokenizer and public-source
allowlisting are verified. The current hosted deployment is separate.

```powershell
uv run reviewpilot-worker --python --repository AryanCodes352/reviewpilot-sandbox --pr 1
# After approval, using the approved sandbox PR with the files above
uv run reviewpilot-worker --python --repository AryanCodes352/reviewpilot-sandbox --pr 1 --publish --enqueue
```
