# Interview notes

- The problem is reviewing a changed Python function in the context of its callers
  and tests. The prototype deliberately limits indexing and reports missing coverage.
- The webhook acknowledges only after a transaction records the delivery and job.
  A worker lease and publication markers support recovery after a process crash.
- Python source is parsed with AST rather than imported or executed. Static resolution
  handles some imports and aliases. Dynamic calls, truncated patches, and ambiguous
  arguments are explicitly incomplete.
- The model must cite submitted evidence and a changed line. A second call challenges
  the claim. The historical run did not establish a net benefit from retrieval or critique.
- The measured historical catch rate was 0/12 in both arms. Context surfaced two
  claims and neither survived adjudication. Eleven of 48 arm runs failed. Those are
  operational and quality findings, not successful evaluations.
- A ten-case synthetic contract check caught 3/5 regressions without flagging the
  five controls. The cases repeat two patterns and are insufficient for generalization.
- The public sandbox demonstrates the GitHub integration. Its comment was generated
  from scripted evidence, so it demonstrates the workflow rather than model accuracy.
- Before expanding scope, independently verify historical labels, measure coverage of
  decision-critical caller and test evidence, and rerun a held-out evaluation.
- In v0.2.0, the Render Free web process wakes on traffic. A GitHub workflow requests
  bounded recovery hourly because GitHub does not resend failed deliveries automatically.
  PostgreSQL leases and quota reservations survive an instance restart.
- Ruff runs selected correctness rules against both Python revisions in isolation.
  Only diagnostics on verified added lines that were absent on base become observations.
- v0.3.0 adds a bounded graph for direct dependencies and re-exports, opt-in
  Pyright, and a primitive AST behavior interpreter. It can suggest an assertion
  for a new exception without running the generated test or importing the package.
- The historical audit found missing anchors in 9/24 buggy comparisons and seven
  completed context-aware misses with an anchor present. Two critic-stage
  rejections on buggy comparisons do not explain the full catch-rate failure.
- The held-out run attributed one bug to the right changed line with the wrong
  exception, and flagged a fixed control. Strict precision was 0/2 and recall
  was 0/2. Two cases remained unmeasured at the quota stop. The hosted preview
  stays scripted.
