# Frozen Python reviewer scope evaluation

The reviewer source was frozen before case selection. The lock covers all 33
Python source files under `src/reviewpilot`. The runner checks the source,
scope manifest, and checkpoint identities before proceeding. The inference
path in this run was deterministic. The current AI layer can reorder a
verified explanation and cannot recover a missed detection.
[Source lock](../evals/frozen_python_reviewer.sha256)

## What qualifies

- A single-argument top-level function whose behavior can be established with
  the existing primitive inputs and supported AST operations. The same input
  must succeed before the change and raise a new `TypeError` or
  `ZeroDivisionError` on a changed head line.
- A unique top-level function called through a literal positional argument
  list in an unchanged, directly importing wrapper. The relevant module
  declarations, binding, and return expression must fit the verifier's
  restrictions. This covers a broken signature or a new return value that
  causes a demonstrable type failure in the wrapper.

These rules describe representable cases. A case can qualify and still be
missed due to retrieval, ranking, anchoring or other reviewer behavior.
Scope is assigned from the upstream source and behavior before the reviewer
is run. A reported or missed finding cannot change the scope label.

## Case search and limits

The search covered the local Click, attrs, and Pluggy histories and public
GitHub commit indexes for eight additional projects. Candidate commits were
screened for a documented defect, matching upstream code and a scope fit.
The additional patch checks included CPython's binomial sampler, pandas
kurtosis, scikit-learn PCA, SymPy quaternion logarithms and minimal
polynomials, Matplotlib's Mollweide transform, and CPython's historical SGI
demo. These depended on methods, additional parameters, symbolic or array
types, or runtime operations outside the verifier. The Mollweide change also
addressed a numerical warning while the upstream patch described the result
as already correct.

Ten fresh historical defects were confirmed from the source change and
upstream tests in the local clones. The manifest records each fix, its
behavioral witness, and the reason for exclusion from the release gate.
Their matched controls are the forward fixes. Their bug comparisons reverse
those fixes to restore the documented defect, so the pairs share source and
are distinct from the original introducing commits. The evaluator reads
original Git blobs and does not execute upstream code or tests.
[Cases and witnesses](../evals/frozen_python_scope_cases.json)

The search did not produce a verified in-scope cohort. The requested ten
in-scope regressions and ten matched controls therefore remain incomplete.
The separately executed scope audit cannot establish release-gate precision
or recall. Prior historical failures and raw checkpoints are unchanged.

## Results

| Cohort | Bug comparisons | Matched controls | Findings | Abstentions | Clean controls flagged |
| --- | ---: | ---: | ---: | ---: | ---: |
| Verified in scope | 0/10 | 0/10 | Unmeasured | Unmeasured | Unmeasured |
| Out-of-scope audit | 10 | 10 | 0 | 20/20 | 0/10 |

All 20 audit comparisons completed. Median wall time was 4.374 seconds,
including context construction. The stub comparison reported
`unsupported_language` in both directions. No model tokens were used and
total cost was ₹0. The gate remains unmet because the in-scope cohort has
no measurements. No hosted settings changed.

## Reproduce

From the repository root with the three existing historical clones and the
pinned local tools, use:

```powershell
$env:TIKTOKEN_ENCODINGS_BASE = (Resolve-Path .local).Path
$env:REVIEWPILOT_PYRIGHT_JS = (Resolve-Path .local/v03-tools/node_modules/pyright/index.js).Path
& .venv/Scripts/python.exe evals/run_frozen_python_scope.py
```

The runner uses Pyright 1.1.407 with the existing local setup and writes
append-only comparisons to `.local/frozen-python-scope-v1.jsonl`. It does
not send source to an external provider. Live AI remains disabled.
