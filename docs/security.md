# Preview security checks

The full suite passed 100 tests with warnings treated as errors, using temporary
loopback PostgreSQL and the local GPT-OSS tokenizer vocabulary. Ruff lint and
format checks passed. A `pip-audit` scan of the locked runtime dependency export
reported no known vulnerabilities. The audit covers package advisories and does
not cover the PostgreSQL server, tunnel binary, or unpublished vulnerabilities.

| Control | Verification |
| --- | --- |
| Webhook authentication | Tests reject malformed signatures and modified request bodies, enforce HTTPS by default, and cap declared and streamed request sizes. |
| Repository and PR scope | Tests cover public installation allowlisting, removal, draft and closed PRs, and stale-head suppression. The worker CLI requires an explicit sandbox repository and PR. |
| GitHub writes | Tests cover short-lived, scoped App authentication, current command-author permissions, duplicate deliveries, and reconciliation after a lost write response. |
| Model input and output | Tests cover explicit hosted-source approval, local quota limits, and rejection of unsupported or duplicate findings. Model responses have no tool or credential access. |
| Hosted recovery | Tests cover signed redelivery of missed sandbox events, rejection of unsigned recovery requests, database readiness, persistent quota backpressure, and exclusion of out-of-scope pull requests from replay. |
| Release contents | The source archive uses an allowlist and is scanned for recognizable private-key and token formats. Local credentials, database files, raw benchmark reports, and logs are excluded. |

For preview use, keep the App installed on only the approved public test
repository. GitHub binds inline reviews to a commit, but a push can still race
the last head check before a summary or reply. The scoped setup and the
historical evaluation support human-supervised testing. [Deployment](deployment.md)
