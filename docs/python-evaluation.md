# Scoped Python reviewer evaluation

The subsequent source freeze and separate historical scope audit are recorded
in [Frozen reviewer scope evaluation](frozen-python-scope.md).

## Why the frozen run missed the bugs

The archives distinguish three problems. The older frozen runs sometimes
omitted accepted anchor lines entirely. The later GPT-OSS 120B run had anchors
for the bug proposals, but candidates frequently cited lines belonging to a
different target than their anchor. Across the raw bug rows, eight review-stage
rejections included an unlinked citation. One of those rows is the independently
excluded StopIteration pair. The run had no malformed responses. These results
identify a target grouping and claim verification problem before the critic,
without isolating model capability as a cause. [Earlier traces](accuracy-debug.md)

| Frozen bug | First observable failure |
| --- | --- |
| Click default-map splitting | The proposal named the correct symptom. It cited a test row disconnected from the anchored base function. |
| attrs frozen exception | The proposal cited source from other targets for the anchored exception declaration. |
| Pluggy unregister | The accepted claim described one helper call. The outer loop called the helper repeatedly and removed all implementations. The actual defect was duplicate hook callers. |
| Click version lookup | The proposal anchored one block and cited an unlinked distribution lookup block. |
| attrs cached-property lookup | The proposal cited a row outside the anchored target's links. |
| Pluggy atomic registration | The proposal named a state leak but cited an unlinked test row. |
| Click fish completion | The proposal cited a test disconnected from the anchored output framing change. |
| attrs dynamic annotations | The proposal named missing annotations but used an unlinked test row. |
| Pluggy StopIteration | The proposal included an unlinked citation. The pair remains excluded because its label could not be verified. |
| Click readline prompt | The proposal described abort output instead of the upstream cursor-position defect. The critic supported it but omitted the required anchor. |

A critique rejection of the readline report did not cost a valid hit. The
reviewer already had the wrong behavior. Conversely, rejecting another
target's citations also discarded plausible leads. The archive alone does
not establish whether every rejected lead was fully correct. The single
published false finding demonstrates that exact quotation and critic
agreement can coexist with an incorrect public consequence.

## New experiments

Development uses three synthetic regressions and three corresponding controls,
with one unchanged caller. The historical manifest was checked against upstream
source and test changes before running any arm. Its three bug cases replay
fixes in reverse and its three controls apply the fixes forward. The controls
are paired with their bug cases. Upstream source was read from Git objects
and never executed. The type-stub case was verified by tuple type semantics and
the added upstream typing example, without executing a type checker from the
upstream repository. [Frozen historical labels](../evals/python_holdout.json)

The LLM arm is the legacy proposal and critique pipeline with deterministic
checks withheld from the prompt. The hybrid arm uses the same detection as the
scoped deterministic arm. GPT-OSS 120B only selects the order of the root cause
and impact for the top proven finding. Its contribution is presentation. It
cannot increase recall or change verification. The initial local budget
rejections were preserved in a separate preflight checkpoint. No completion
was dispatched for those rejections.

| Dataset and arm | Precision | Recall | False findings | Flagged clean | Abstained | Median wall | Input / output tokens | Malformed / calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Development, deterministic | 3/3 | 3/3 | 0 | 0/3 | 3/6 | 1.69 s | 0 / 0 | 0/0 |
| Development, LLM | 3/4 | 3/3 | 1 | 1/3 | 2/6 | 2.68 s | 8,785 / 3,103 | 0/12 |
| Development, hybrid | 3/3 | 3/3 | 0 | 0/3 | 3/6 | 1.46 s | 677 / 359 | 0/3 |
| Historical, deterministic | Undefined | 0/3 | 0 | 0/3 | 6/6 | 4.05 s | 0 / 0 | 0/0 |
| Historical, LLM | 0/3 | 0/3 | 3 | 1/3 | 3/6 | 19.09 s | 14,268 / 3,225 | 0/11 |
| Historical, hybrid | Undefined | 0/3 | 0 | 0/3 | 6/6 | 3.53 s | 0 / 0 | 0/0 |

Manual grading confirmed all three historical LLM reports were off target.
Click's report concerned prompt input raising the wrong exception. The
registered bug was normal file iteration incorrectly aborting. The Pluggy
bug report claimed blocked entry points could be registered, while the
regression involved a valid falsy plugin surviving unregister. On the clean
control the LLM called removal of that plugin a defect, reversing the upstream
test's expected result. The live runs used 23,730 input and 6,687 output tokens
across 26 completions with cost ₹0 on the previously confirmed Free account.

The historical abstentions have distinct causes. Click needs iterator protocol
and exception propagation across methods. The attrs case needs stub-aware
type analysis with a downstream typing witness. Pluggy needs state tracking
across method calls and a truthiness override. These cases probe the limits
of the implementation and supply no real-world positives for its narrow
direct-import verifier. The synthetic results demonstrate the mechanism only.

## Running and release gate

Install pinned Pyright as shown in the README. Set `TIKTOKEN_ENCODINGS_BASE`
to the directory holding the pinned `o200k_base.tiktoken` vocabulary.
The historical runner expects the three approved repository clones under
`.local/historical`. It reads only Git blobs at the pinned commits, and the
manifest hash prevents resuming on changed labels. The runner appends results
under `.local/python-review-*.jsonl` and uses the shared Groq quota database.

```powershell
uv run python evals/run_python_review.py holdout python
uv run python evals/run_python_review.py holdout llm --confirm-free-and-approved
uv run python evals/run_python_review.py holdout python_ai --confirm-free-and-approved
```

Keep the scoped deterministic reviewer as the local candidate. Hosted
inference requires an independently verified, in-scope real-world holdout
with at least 80% precision, 70% recall and under 5% malformed responses, plus
a successful approved live sandbox test of the release code. The current
trial did not pass this gate. Existing deployment and released artifacts
remain in place.
