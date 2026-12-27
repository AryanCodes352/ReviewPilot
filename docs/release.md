# ReviewPilot v0.3.0 preview

## Diagnostic review preview branch

- Compare new Ruff and Pyright diagnostics against the pinned merge base.
- Publish an exact inline comment when the reported line was added. Report
  diagnostics on unchanged lines in the PR summary.
- Limit the live sandbox to two validated diagnostic rules and Groq Free
  repair advice to Ruff undefined names. The worker keeps suggested edits
  advisory. [Coverage and release limits](diagnostic-coverage.md)

## Unreleased Python candidate

- Added bounded, base/head verification for a subset of Python cross-file call
  regressions, with explicit abstention and source-anchored repair guidance.
- Added an optional Groq Free explanation step for verified findings, behind the
  existing public-source approval and quota controls.
- Preserved the previous benchmarks, including the frozen 0/9 strict recall
  result. The fresh historical trial did not validate the scoped candidate for
  hosted release. [Evaluation](python-evaluation.md)
- The branch is ready for local inspection and demonstration. Publishing and
  deployment require review and passing the documented validation gate.

ReviewPilot is a scoped Python PR review prototype. It verifies GitHub App
events, queues jobs in PostgreSQL, and uses diff and Python AST evidence to
anchor sandbox comments. The worker reconciles retries, checks the PR revision
before writing, and can update a sticky summary or reply in an existing thread.
The source is available under the [MIT License](../LICENSE).

This release adds local Python dependency tracing across resolved calls and
re-exports, snapshot-based Pyright and Ruff diagnostics, and regression test
candidates from a bounded AST interpreter. The interpreter avoids running
repository code. A compact Groq protocol restores source quotes from exact
submitted line references and evaluates each supported claim in a second pass.
Local users can opt in with `reviewpilot-review --provider groq --compact-evidence`
and the existing Free account and public-fixture approvals.

The supported detection patterns cover a newly required parameter at a
statically resolved caller and a changed return path that can send `None`
into arithmetic. Dynamic dispatch, unresolved signatures, and missing changed
lines can lead to abstention. The scoped Ruff pass compares base and head and
retains only new correctness diagnostics attached to verified added lines.
Keep human review in the loop.

The frozen historical benchmark caught 0/12 target bugs in each arm, with
11 failures across 48 attempts. The separate historical pilot caught 0/3
target bugs and flagged 2/4 clean controls. The ten-case synthetic Groq
evaluation caught 3/5 seeded bugs, with 3/3 finding precision and no flags
on five clean controls. The GitHub demo used scripted findings.
In the v0.3.0 holdout, four of six comparisons ran before the quota stop.
Strict precision and recall were both 0/2. One report anchored the expected
bug but gave the wrong exception, and one falsely flagged a fixed control.
Hosted inference remains disabled. The v0.2.0 Render and Neon deployment
continues to serve the scripted sandbox.
[Evaluation details](evaluation.md) · [Demo walkthrough](demo.md)

## Publication checklist

- Scan the staged source for credentials before pushing to the public source
  repository. Keep the GitHub App installation limited to the separate demo repository.
- Tag the reviewed commit `v0.3.0` and publish it as a GitHub prerelease. Review
  the rendered README, Mermaid diagram, and demo links.
  [GitHub release instructions](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)
- Verify the release checks and use the time-boxed deployment runbook for a
  supervised demo. [Security checks](security.md) · [Deployment](deployment.md)
