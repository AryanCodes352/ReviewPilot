# ReviewPilot v0.1.0 preview

ReviewPilot is a scoped Python PR review prototype. It verifies GitHub App
events, queues jobs in PostgreSQL, and uses diff and Python AST evidence to
anchor sandbox comments. The worker reconciles retries, checks the PR revision
before writing, and can update a sticky summary or reply in an existing thread.
The source is available under the [MIT License](../LICENSE).

The supported detection patterns cover a newly required parameter at a
statically resolved caller and a changed return path that can send `None`
into arithmetic. Dynamic dispatch, unresolved signatures, and missing changed
lines can lead to abstention. Keep human review in the loop.

The frozen historical benchmark caught 0/12 target bugs in each arm, with
11 failures across 48 attempts. The separate historical pilot caught 0/3
target bugs and flagged 2/4 clean controls. The ten-case synthetic Groq
evaluation caught 3/5 seeded bugs, with 3/3 finding precision and no flags
on five clean controls. The GitHub demo used scripted findings.
[Evaluation details](evaluation.md) · [Demo walkthrough](demo.md)

## Publication checklist

- Scan the staged source for credentials before pushing to the public source
  repository. Keep the GitHub App installation limited to the separate demo repository.
- Tag the reviewed commit `v0.1.0` and publish it as a GitHub prerelease. Review
  the rendered README, Mermaid diagram, and demo links.
  [GitHub release instructions](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)
- Verify the release checks and use the time-boxed deployment runbook for a
  supervised demo. [Security checks](security.md) · [Deployment](deployment.md)
