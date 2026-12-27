# Accuracy debugging checkpoint

This is a local evaluation checkpoint for the v0.3.0 codebase. The historical
results were preserved. The current patches have development evidence for
specific fixes. They have not demonstrated a held-out accuracy improvement.

## v0.3.0 case traces

| Case | Ground truth and submitted context | Candidate, critic and final outcome | Replay after the fix |
| --- | --- | --- | --- |
| Pluggy warning frame regression | Extracting validation adds a stack frame. The warning remains, but points inside pluggy. The request had the new helper and prior caller separately, with no tracked receiver edge or previous-region link. Static checks had no proof. | The proposal claimed the warning disappeared. Its base citation was outside the new helper's evidence group, so it failed before critique. The final review abstained. | The helper now receives a verified prior-region excerpt and lexical receiver links at lines 373 and 390. This recovers evidence. It does not prove the model will diagnose warning attribution. |
| Pluggy warning frame fix | The corrected stack level restores warning attribution. The request contained the changed lines. Static checks had no proof. | No candidate, critique, or reported finding. | Preserved as a clean development control. |
| Click length hint regression | When `len()` raises `AttributeError`, the narrowed handler leaves it uncaught. Both handler versions were submitted. Static checks had no proof at the time. | The proposal found the right handler and trigger, but said `TypeError` escaped. The critic confirmed that `AttributeError` was no longer caught and accepted the contradictory report. | The exception-route check rejects the archived claim before critique. This removes the incorrect explanation and does not recover a correct report. |
| Click length hint fix | The broadened handler still attempts the fallback attribute lookup. Both handler versions were submitted. Static checks had no proof. | The proposal said the fallback was skipped. The critic explicitly said the head does perform the fallback and still supported the report. This was a false positive. | The new check rejects the archived claim before critique because the stated trigger enters the handler and attempts the claimed missing lookup. |
| attrs property getter bug and fix | The pinned pair concerns zero-argument `super()` and a slotted class replacement. | The Free ledger stopped before dispatch. There are no candidate or critic records for either case. | Unmeasured. |

The receiver links describe lexical lookup. Subclass overrides remain possible,
so those links are not proof of runtime dispatch. The exception verifier
applies only to an anchored `try`/`return` with standard, unshadowed exception
names, a matching explicit trigger, and a contradictory consequence in a
supported form. It abstains from adjudicating general descriptive prose.

## v0.2.0 case traces

| Case | Outcome and failure stage |
| --- | --- |
| Click dash input bug | The proposal described the unbound variable on the dash path, with an imprecise title. Its consequence exceeded the local schema limit. No critic call and no report. |
| Click dash input fix | No candidate or final report. |
| attrs namedtuple bug | The proposal referred to a TypeError but described the wrong fallback. The initial evidence gate rejected it before critique. |
| attrs namedtuple fix | No candidate or final report. |
| Pluggy staticmethod bug | The request completed without a candidate. The archive does not demonstrate a particular critic or schema failure. |
| Pluggy staticmethod fix | The candidate treated the repair as a possible regression. Its consequence and test prose exceeded local schema limits. No critic call and no report. |

## Older frozen benchmark case audit

The original artifact has reports, per-stage status, and rejection counts. It
does not retain all raw candidate and critic payloads. The table records the
first failure shown by the saved evidence. `Anchor absent` means no accepted
target location was sent. `No report` means the response passed structural
checks and emitted no final target finding. It does not identify the model's
private reasoning.

| Historical regression | Diff-only arm | Context-aware arm |
| --- | --- | --- |
| Click parameter source | Anchor present, malformed | Anchor absent, invalid evidence |
| attrs nested validator state | Anchor present, no report | Anchor present, no report |
| Pluggy None plugin compatibility | Anchor present, no report | Anchor present, no report |
| Click callable flag default | Anchor present, malformed | Anchor present, no report |
| attrs pre-init defaults | Anchor absent, malformed | Anchor absent, no report |
| Pluggy mutable hook dispatch | Anchor absent, incomplete response | Anchor absent, off-target report |
| Click TypedDict runtime behavior | Anchor absent, no report | Anchor absent, no report |
| attrs transformer order | Anchor absent, no report | Anchor absent, malformed |
| Pluggy bound method names | Anchor present, invalid evidence | Anchor present, no report |
| Click short help abbreviation | Anchor present, malformed | Anchor present, no report |
| attrs forward ClassVar | Anchor present, invalid critique evidence | Anchor present, no report |
| Pluggy declined entry point | Anchor present, invalid evidence | Anchor present, critic rejected as unsupported |

The frozen context arm also falsely flagged the clean Click envvar-help
control. Its empty-sequence warning did not match the expected fixed
behavior. The mutable-hook report focused on removed internal attributes
instead of the benchmark's dispatch failure. Neither counts as a true positive.

## Development comparison

The same scripted candidate and unsupported critic verdict were replayed on
a small function where an interpreter-validated zero divisor succeeds on base
and fails on head. The verified proof cites the exact base return and changed
head line. The deterministic-only and hybrid modes each returned one proof.
LLM-only returned no finding after the scripted veto. Hybrid kept the proof
and discarded the separately rejected model candidate. This establishes a
runtime invariant for proved claims, not comparative model accuracy.

For a fresh focused comparison, each model received the same two synthetic
exception-routing scenarios in one strict-JSON request. GPT-OSS 120B got both
right in 627 ms using 312 input and 179 output tokens. GPT-OSS 20B got one of
two right in 528 ms using 312 input and 79 output tokens. It incorrectly kept
the fallback result after the relevant exception was removed from the handler.
Both responses parsed. This measures a narrow routing task, separate from the
end-to-end review and critique pipeline.

The earlier v0.3.0 matched end-to-end comparison remains available. Both
models caught the synthetic seed and left the guarded control clean. Their
summed API times were 1.60 s and 1.96 s for 120B and 20B, respectively. Neither
development comparison contributes to the live holdout score.

## New historical evaluation and release gate

The frozen manifest contains ten public fixes from Click, attrs, and pluggy.
Each is evaluated in both directions. Reversal restores the earlier defect
and the forward fix is a control for that specific defect. The directions
are paired, and reversals are not the original introducing commits.
The offline evaluator uses source objects and does not execute historical
repository code. [Frozen set](../evals/v04_holdout.json)

| Mode | Completed | Strict precision | Recall | Clean controls flagged | Malformed model responses |
| --- | ---: | --- | ---: | ---: | --- |
| Deterministic-only, original set | 20/20 | Undefined, zero reports | 0 target reports | 0 | No model calls |
| LLM-only | 0/20 | Unmeasured | Unmeasured | Unmeasured | Unmeasured |
| GPT-OSS 120B hybrid | 20/20 | 0/1 | 0/9 | 0/9 | 0/24 responses |

The original run abstained 20 times. Median end-to-end analysis took 4.50 s
and Pyright ran on all 20 comparisons. Ruff and Pyright emitted diagnostic
leads, including an argument diagnostic on a fixed control. No diagnostic
met the proof gate. The archived raw results are retained unchanged.

The label audit could not verify the StopIteration pair as registered.
The parent's history already includes `9cf2eaa`, and the parent source
contains the exception-identity check attributed to the later change. Its
two results remain in the archive and are excluded from strict scoring.
The separate Click help-hint supplement uses an upstream test asserting the
usable spelling after shadowing and has its own manifest and result file.
[Supplement](../evals/v04_holdout_supplement.json)

The supplement completed both comparisons with no findings. Across the nine
remaining original pairs and the separate confirmed supplement, deterministic
recall was **0/10**, false positives were **0/10**, and all 20 comparisons
abstained. Precision is undefined because there were no reports. This excludes
the unverified pair from the score while preserving its two raw results.

## Resumed GPT-OSS 120B hybrid run

All 20 original comparisons completed on Groq Free. The predeclared
StopIteration pair remains in the raw checkpoint and outside the strict
score. Strict grading therefore covers nine bugs and nine controls. The
supplement was previously run only in deterministic mode and was not included
in this live run.

The only emitted finding correctly described one call to Pluggy's
`_remove_plugin`, which deletes the first matching implementation. Its claimed
public consequence was incorrect. `unregister` obtains duplicate hook callers
and invokes `_remove_plugin` on each occurrence, so it still removes all
implementations. The report never identified the actual duplicate-return bug
in `get_hookcallers`. The critic accepted the helper-level account without
checking the public caller. Count this as one incorrect finding and a missed
target, even though it came from a buggy comparison. [Upstream fix](https://github.com/pytest-dev/pluggy/commit/20d8143f127a4d7526dbbea441857b4b80ec8bdd)

The full run recorded 19 abstentions, 11 candidate evidence rejections, two
critique evidence rejections, and one unsupported critique verdict. There were
no malformed responses or incomplete comparisons. Provider usage was 51,544
input tokens and 6,464 output tokens across 20 review and four critique calls.
Median end-to-end latency was 8.67 seconds, including context preparation and
quota waits. Median summed API time per comparison was 0.85 seconds. The raw
checkpoint is `.local/v04-holdout-hybrid.jsonl`. Cost was ₹0.

The run met the malformed-output target below 5%. It missed precision ≥80%
and recall ≥70%. Hosted inference remains disabled and no new release was
published. The LLM-only arm remains unmeasured.
