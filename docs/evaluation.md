# Evaluation report

## v0.2.0 held-out historical replay

This set used three previously unused public fixes from Click, attrs, and
pluggy. Each fix was replayed forward as a control and reversed to restore the
bug in a separate comparison. The six comparisons share three paired cases.
These are regression replays from real source history. The reversed changes
do not represent the original bug-introducing commits. Behavioral probes
failed on all three buggy revisions and passed on all three fixed controls.
[Pinned cases](../evals/v02_holdout.json) · [Label verifier](../evals/verify_v02_labels.py)

| Measure | GPT-OSS 120B on Groq Free |
| --- | ---: |
| Attempted / completed | 6 / 4 |
| Target bugs caught | 0/3 |
| Finding precision | Undefined, zero findings |
| Clean controls falsely flagged | 0/3 attempted, 0/2 completed |
| Completed comparisons with no finding | 4/6, including 2 bug cases |
| Malformed responses | 2/6, one buggy case and one control |
| API latency, median / maximum | 1.06 s / 1.53 s |
| End-to-end latency, median / maximum | 2.45 s / 59.53 s |
| Input / output tokens | 15,217 / 2,751 |

End-to-end time includes context retrieval and conservative minute-quota
waiting. The evidence gate discarded the attrs regression candidate because
its cited location did not pass validation. No candidate advanced to critique.
Both malformed responses were valid JSON with fields exceeding local schema
length limits. Both exceeded the consequence limit, and one also exceeded the
regression-test limit.
The scoped deterministic checks also produced zero actionable diagnostics on
these comparisons. The new run used its own ignored checkpoint, preserving
all historical reports. Cost was ₹0 on Groq Free. The preview has no evidence
of improved real-world recall and remains supervised.

## Historical comparison

The frozen comparison contains 12 labeled bug-introducing changes and 12 clean
controls from Click, attrs, and pluggy. The baseline sees verified diff hunks.
The context arm can also see retrieved definitions, callers, imports, and tests.
Both use the same model, budget, and confidence threshold.

| Measure | Diff-only | Context-aware |
| --- | ---: | ---: |
| Completed | 17/24 | 20/24 |
| Target bugs caught | 0/12 | 0/12 |
| Precision | Undefined, 0 claims | 0/2 |
| Clean controls falsely flagged | 0/10 completed | 1/9 completed |
| Case accuracy, completed | 10/17 | 8/20 |
| API latency p50 / p95 | 1.11 / 1.88 s | 0.65 / 2.22 s |
| Input / output tokens | 53,358 / 11,576 | 57,764 / 7,274 |

Seven baseline runs and four context runs failed. Nine failures were malformed
model output, one was incomplete, and one was a transport error. Missing and
failed runs are not clean reviews. The evidence audit found that 9 of 24 buggy
case/arm comparisons omitted every accepted target anchor from the model prompt.
The behavioral labels require further independent adjudication. These small samples
do not establish population performance. The original local run and adjudication
are preserved under the ignored `.local` directory.

## Separate historical pilot

Seven cases ran after retrieval and output changes. The pipeline caught 0 of 3
target bugs and made two claims, both on the four clean controls. Finding
precision was 0/2. All seven responses parsed. An eighth planned case did not
run and is excluded from those denominators. This pilot leaves the frozen
comparison intact.

## Contract fixture evaluation

Ten new synthetic cases covered variants of two patterns, adding a required
parameter and returning `None` into arithmetic. Groq surfaced 3 of 5 seeded
regressions, with 3/3 finding precision, no flags on five clean controls, and
seven cases without a finding. Two of those abstentions were bug cases. The
cases are closely related and should not be interpreted as ten independent
real-world projects. Input and output usage was 11,000 and 2,365 tokens.
Median review wall time was 0.65 seconds. The slowest case took 58.49 seconds.

## Operational smoke test

The v0.2.0 Render preview passed liveness and Neon-backed readiness. After one
deliberately missed sandbox delivery, the authenticated recovery request
triggered a new signed GitHub redelivery. It and a repeat delivery returned
HTTP 202. Neon showed one durable job, completed, and zero model reservations.
Unsigned webhook and recovery requests each returned HTTP 401.

The original v0.1.0 tunnel test is preserved below.

GitHub redelivered a real sandbox `ready_for_review` event twice. Both
deliveries returned HTTP 202 and produced one durable job, which completed.
GitHub recorded delivery times of 1.05 and 0.39 seconds. The original delivery
failed with HTTP 530 after the temporary tunnel expired.
The sandbox review included an inline suggestion, a sticky summary and two
thread replies. The synthetic review used a fake provider.

## Release decision

The proposed 8/12 historical catch-rate gate and 80% precision gate were not met.
Human preview remains required. The observed inference cost was ₹0 on the
confirmed Groq Free account. Internal counters cannot verify an invoice.
