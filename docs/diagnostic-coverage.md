# Python diagnostic review preview

ReviewPilot compares Ruff and Pyright diagnostics on the pinned merge base and
pull request head. It reports diagnostics introduced in reviewed Python files.
Diagnostics on added lines can become inline comments after the worker
revalidates the current head and exact source line. Diagnostics on unchanged
lines appear in the summary. This distinction matters when a removed import
introduces an undefined name elsewhere in the same file.

Groq Free receives the rule, diagnostic text and one bounded source line. It
can attach an explanation and a proposed repair. It cannot change the
diagnostic, source anchor, or whether the diagnostic is reported. Proposed
repairs are advisory text for human review. The worker does not apply them or
offer them as GitHub one-click suggestions.

## Measured historical coverage

The dataset contains three verified diagnostic fixes and their three paired
forward-fix controls. The backward comparisons restore genuine upstream
defects using the exact Git trees. These are a small, rule-focused regression
set from one repository. They include one previously audited Click defect.
ReviewPilot never ran upstream code. [Case manifest](../evals/diagnostic_cases.json)

| Upstream defect | Analyzer and rule | Expected sites | Reported |
| --- | --- | ---: | ---: |
| Missing `sys` import | Ruff `F821` | 2 | 2 |
| Unbound stat result on a dash input | Pyright `reportPossiblyUnboundVariable` | 2 | 2 |
| Uninitialized chained completion context | Pyright `reportPossiblyUnboundVariable` | 2 | 2 |

Detection covered **3/3 bugs** and **6/6 reported diagnostics** matched the
audited locations. **0/3 clean controls** were flagged. Median wall time was
4.50 seconds without inference and 3.66 seconds in the Groq-assisted run.
These unpaired timing measurements include context building and local process
startup and cannot establish a speed improvement from inference. The Groq
arm used **1,014 input tokens and 531 output tokens** across three valid
structured responses. Cost was ₹0 on Groq Free.

Two additional historical fix pairs were checked separately. The ctypes
typing fix produced no selected reports in this configuration. The attrs
generated-initializer defect was missed. Its fixed control triggered an
unrelated `reportAssignmentType` on an attrs field declaration. These are
limitations of the broader integration, and neither pair contributes to
the restricted coverage numbers.

## Live scope

Restricted reviews publish Ruff `F821` and Pyright
`reportPossiblyUnboundVariable`. Only F821 receives live AI repair guidance.
Both generated missing-import repairs matched the upstream correction.
Several generated Pyright repairs failed to preserve the exact control-flow
contract. For example, calling `os.stat` unconditionally would change Click's
dash handling. Pyright messages therefore remain analyzer-authored.
The small validation set supports a controlled public sandbox preview.
It provides no evidence for general Python bug recall or wider deployment.

The live restricted worker used the installed GitHub App, a scratch
PostgreSQL queue, and Groq Free to publish the synthetic F821 finding at
line 3 of sandbox PR #2. The worker recorded 298 input tokens and 139 output
tokens for that review. The existing hosted preview and sandbox PR #1 were
left in place. [Live diagnostic review](https://github.com/AryanCodes352/reviewpilot-sandbox/pull/2#discussion_r5067411933)

The earlier historical failure records remain separate.
[Previous frozen evaluation](frozen-python-scope.md)

## Reproduce locally

Use the existing pinned Pyright and tokenizer settings from the README.
The evaluation runner writes distinct local and Groq checkpoints.

```powershell
uv run python evals/run_diagnostic_review.py
uv run python evals/run_diagnostic_review.py --groq-free-and-approved
```

For a live sandbox test, pass `--diagnostics --groq-free` to the existing
worker after verifying the local database allowlist, public sandbox, selected
App installation, pinned tools, and available Groq Free quota. Without
`--publish`, the worker checks GitHub access without writing. The hosted app
requires both `REVIEWPILOT_DIAGNOSTICS=1` and
`REVIEWPILOT_GROQ_FREE_VERIFIED=1` to enable AI. Keep both flags off wherever
the live preview has not been approved.
