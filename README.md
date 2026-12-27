# ReviewPilot

ReviewPilot is a scoped GitHub App prototype for reviewing Python pull requests. It verifies signed webhooks, queues work in PostgreSQL, retrieves changed functions and callers, and can post a comment review and one sticky summary on an explicitly approved public sandbox.

**v0.4.0 diagnostic research preview.** The restricted hosted mode covers Ruff
undefined names on one approved public sandbox PR. Maintainers approve an
exact head and base revision before AI can run. Generated repair text is
advisory. [Measured coverage](docs/diagnostic-coverage.md)

ReviewPilot is available under the [MIT License](LICENSE).

## Diagnostic review preview

The diagnostic mode matched six diagnostic locations across three historical
Click fixes and flagged none of the three paired controls. Those results
cover Ruff undefined names and Pyright possibly unbound variables together.
The hosted release is narrower. Only Ruff F821 is published, and only after
maintainer approval. The earlier frozen general-review run correctly caught
0/9 verified bugs and abstained on 19/20 comparisons. [Diagnostic evaluation](docs/diagnostic-coverage.md) · [Previous failures](docs/accuracy-debug.md)

## Python evidence-first candidate

The local candidate demonstrates concrete Python runtime regressions before it
creates an inline finding. It checks a small subset of primitive expressions and
direct imported calls across pinned base and head snapshots. Its findings show
the changed line, the caller or base witness, the resulting exception, and a
repair with a regression assertion. Ruff and Pyright diagnostics help prioritize
verified findings. Insufficient evidence produces an explicit abstention.

The deterministic reviewer caught all three synthetic development bugs and
flagged none of their controls. It abstained on all six fresh historical
comparisons. The general-review candidate is available for local evaluation.
[Evaluation](docs/python-evaluation.md) · [Reproducible demo](docs/demo.md)

[Architecture](docs/architecture.md) · [Evaluation report](docs/evaluation.md) · [Demo walkthrough](docs/demo.md) · [Interview notes](docs/interview.md) · [₹0 deployment runbook](docs/deployment.md) · [Release notes](docs/release.md)

## Preview deployment

[v0.4.0 GitHub prerelease](https://github.com/AryanCodes352/ReviewPilot/releases/tag/v0.4.0) · [Diagnostic sandbox PR](https://github.com/AryanCodes352/reviewpilot-sandbox/pull/2) · [Render health](https://reviewpilot-preview.onrender.com/healthz)

The ₹0 preview runs on Render Free with an isolated Neon Free database. Render
can sleep on idle, and the hourly recovery workflow checks for missed sandbox
deliveries. Hosted enablement is managed separately from the release. The
diagnostic worker requires verified Free credentials and a maintainer comment
`@reviewpilot-aryancodes352 review <head-sha> <base-sha>` on the configured PR.
The host caps inference at 2 requests per minute, 12 requests per day and
12,000 tokens per day. [Deployment runbook](docs/deployment.md)

In the live cutover test, a deliberately missed sandbox delivery was recovered.
The recovered and repeat deliveries both returned HTTP 202. Neon recorded one
completed job, and the service rejected unsigned webhooks with HTTP 401.

## Local v0.3.0 analysis

The context engine follows statically resolved imports, re-exports, callers,
and direct dependencies. Ruff and optional Pyright compare base and head and
keep new diagnostics on verified changed lines. A bounded AST interpreter can
probe small functions with primitive inputs and suggest an assertion when a
new exception appears. Generated tests and repository code are never executed
by this interpreter. Dynamic calls and unsupported expressions can lead to
abstention.

To enable the optional, pinned Pyright analyzer locally, use Node.js and run
these PowerShell commands before `reviewpilot-context` or the evaluation runner.

```powershell
npm install --prefix .local/v03-tools --ignore-scripts --no-fund pyright@1.1.407
$env:REVIEWPILOT_PYRIGHT_JS = (Resolve-Path .local/v03-tools/node_modules/pyright/index.js).Path
```

## Run locally

Use Python 3.12+, [uv](https://docs.astral.sh/uv/), and a local PostgreSQL 14+ cluster. Run these commands from the project directory in PowerShell. The example assumes a scratch cluster on loopback port 55437 with a local role named `reviewpilot` that can create databases. Adapt the role, port, and authentication to your local cluster.

```powershell
uv sync --locked
createdb -h 127.0.0.1 -p 55437 -U reviewpilot reviewpilot_dev
$env:REVIEWPILOT_DATABASE_URL = 'postgresql+psycopg://reviewpilot@127.0.0.1:55437/reviewpilot_dev'
$env:REVIEWPILOT_WEBHOOK_SECRET = 'local-fixture-secret'
uv run --no-sync alembic upgrade head
```

Seed the public sandbox fixture into the local allowlist.

```powershell
psql -h 127.0.0.1 -p 55437 -U reviewpilot -d reviewpilot_dev -c "INSERT INTO repositories (repo_id, installation_id, owner, name, enabled, public) VALUES (9000000011, 8000000023, 'sandbox', 'demo', true, true);"
$env:REVIEWPILOT_LOOPBACK_HTTP = '1'
uv run --no-sync uvicorn reviewpilot.api:create_app --factory --host 127.0.0.1 --port 8000 --no-proxy-headers
```

`GET /healthz` reports API liveness. `POST /webhooks/github` requires HTTPS by default. The loopback flag is for local fixture replay over HTTP. The webhook limit is 2 MiB. Valid deliveries receive an empty HTTP 202 after commit. A repeated delivery ID gets the same response. If persistence fails, the API logs the delivery ID and returns 503 so the signed delivery can be replayed.

Approved public PRs can enqueue on open, reopen, push, or ready-for-review. Drafts are skipped. Closing a PR or converting it to a draft cancels queued work. Pushes extend the debounce window to 10 seconds after the latest accepted push. Repository removal or App uninstall disables the affected allowlist entries and cancels their pending jobs.

Jobs refer to a PR so the worker can fetch its current revision. GitHub's PR update timestamp filters older snapshots. Events with identical timestamps remain eligible because the timestamp cannot establish their order. The worker checks the current state again before publication.

## Run the signed fixtures

```powershell
$env:REVIEWPILOT_TEST_DATABASE_URL = 'postgresql+psycopg://reviewpilot@127.0.0.1:55437/postgres'
uv run --no-sync pytest -q
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
```

The suite creates and drops its own randomly named PostgreSQL database. It exercises the API in process, applies and rolls back the Alembic migration, replays signed fixtures, and forces a database commit failure to check that a failed acknowledgment can be retried safely.

## Build a context report

```powershell
uv run --no-sync reviewpilot-context --repo 'C:/path/to/local/repository' --base main --head feature
```

The command resolves both refs and reads committed blobs from the merge base and head. The JSON report includes verified hunk line maps, per-file exclusion reasons, and numbered evidence with a revision, path, and line range. The index reads up to 150 Python files or 2 MB per revision. It prioritizes changed files and looks for up to two callers and one direct or one-hop test per touched function. Dynamic calls stay unresolved.

Evidence is packed separately for review and critique. Input caps are 3,000 and 2,000, with 1,000 reserved for each completion, including reasoning. The preview reserves 300 input units for prompt overhead and 100 for safety per stage. Across both stages, a file contributes at most 1,200 source units. Reduced and omitted excerpts are listed by evidence ID.

With a local `o200k_base.tiktoken` vocabulary, the report counts evidence using the GPT-OSS tokenizer. Set `TIKTOKEN_ENCODINGS_BASE` to the directory containing that file. Without the vocabulary, the report labels its unit `utf8_byte_upper_bound` and uses a conservative bound for the byte-pair tokenizer. [Download the public vocabulary](https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken).

```powershell
uv run --no-sync pytest -q tests/test_context.py
```

The cart fixture links a changed return value to two callers and a checkout regression test. The exact-token test runs when the local vocabulary is configured.

## Preview an AI review

Start with the scripted provider. The CLI emits a local JSON report with deterministic observations, findings that passed critique, coverage, risk, and per-stage usage and latency. Deterministic checks compare Python parse results, signatures, explicit return shapes, and test references. Review integrations can supply `ImportRule` entries to flag newly introduced imports that violate declared project policy.

```powershell
uv run --no-sync reviewpilot-review --provider fake
uv run --no-sync pytest -q tests/test_review.py
```

The Groq smoke test accepts only the pinned synthetic cart fixture. Run it after confirming that the dedicated Free organization has no payment method or automatic upgrade, GPT-OSS 120B is enabled, and the fixture is approved for sharing. Provide the key through `GROQ_API_KEY` or the ignored `.local/groq-api-key.txt` file. Set `TIKTOKEN_ENCODINGS_BASE` to the folder containing the local vocabulary.

```powershell
uv run --no-sync reviewpilot-review --provider groq --confirm-free-account --approve-public-fixture
```

Use the CLI limit flags to lower the defaults if your [Groq organization limits](https://console.groq.com/settings/limits) are stricter. The quota ledger reserves a shared model slot, checks minute and rolling daily limits, reconciles observed usage, and respects reset headers. An attempt with no returned usage keeps its reservation charged against quota. The review makes at most two completion requests. A failed critique yields an incomplete report without releasing candidates. The tool makes no GitHub writes and does not publish or deploy anything.

### Synthetic accuracy check

The pinned evaluation manifest contains three regressions and three controls, including a guarded caller and a failure already present on base. The runner records the numbered evidence, structured decisions, exact-anchor matches, incomplete cases, and provider usage. It shares the smoke test's quota ledger and only submits the pinned synthetic sources.

```powershell
uv run --no-sync python evals/run_cart_evaluation.py --confirm-free-and-approved --output .local/groq-evaluation.json
```

The expected outcomes and the reasons for each label are in `evals/cart_cases.json`.

### Historical evaluation

The holdout in `evals/historical_cases.json` pins the actual parent and bug-introducing
commit for 12 regressions and the parent and head for 12 clean changes. Each case includes
repository, license and PR provenance. For a regression the PR is the later fix, while the
model sees only the pinned earlier comparison. Both arms use the same prompts, model and
confidence threshold. The diff-only arm receives verified hunks. The context arm can also
receive code definitions, resolved calls, imports and tests from those two revisions.

Place complete local clones of Click, attrs and pluggy in `.local/historical` as
`click`, `attrs` and `pluggy`. Use the exact tokenizer setup from the synthetic check.
Run only with approval to share snippets from all three public repositories and a verified
Groq Free organization.

```powershell
uv run --no-sync python evals/historical.py --confirm-approved-free --output .local/m5-historical-runs.json
uv run --no-sync python evals/score_historical.py --runs .local/m5-historical-runs.json --grades .local/m5-historical-grades.json
```

The evaluation writes its checkpoint after each arm. It keeps prior results when resumed
with the same case and prompt hashes. Exit code 75 indicates a quota pause. The scorer
requires a reasoned label for every shown claim and distinguishes missing, failed and
completed runs. Provider latency measures the API calls. Review elapsed time also includes
local processing and any quota wait. Neither arm publishes to GitHub.

The default rolling token cap is 70,000. For a verified Groq Free account,
`--tokens-day 175000` opts this benchmark into a higher cap while retaining
the shared ledger, minute limits, request limits, and provider cooldowns.
Use a limit below the account's actual Free allowance.

The opt-in pilot protocol uses absolute citation references and recovers quotes
from the exact snippets sent to the model. It prioritizes caller evidence and
asks the critic to verify the caller and look for guards. Run it on the separate
synthetic fixtures using `evals/run_cart_evaluation.py --pilot-protocol` with
the documented Free-account flags and a separate output path.

The live webhook smoke test uses the existing sandbox PR and an actual GitHub
`ready_for_review` delivery. The harness starts and stops a temporary Quick Tunnel, asks
GitHub to redeliver that event twice, and records both HTTP statuses and the single
durable job in `.local/m5-webhook-result.json`.

## Publish on the approved sandbox

The current worker is scoped to the named sandbox repository and PR. Keep it in
preview while the historical evaluation fails its release gates. The live
contract evaluation in `evals/contract_cases.json` exercises repeated variants
of two narrow patterns and should not be treated as a broad quality benchmark.

Register the GitHub App for your account with **Contents** read and **Pull requests** read/write. GitHub grants metadata access with the installation. Install the App using **Only select repositories** and select `reviewpilot-sandbox`. Generate a PEM in the App's credentials settings and save it outside version control. [GitHub App private keys](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps).

```powershell
$env:REVIEWPILOT_GITHUB_APP_ID = '<numeric App ID>'
$env:REVIEWPILOT_GITHUB_PRIVATE_KEY_FILE = 'C:/path/to/github-app.pem'
$env:REVIEWPILOT_BOT_SLUG = '<App slug without [bot]>'
uv run --no-sync alembic upgrade head
uv run --no-sync reviewpilot-worker --repository AryanCodes352/reviewpilot-sandbox --pr 1 --allow-sandbox
```

The last command signs in as the App, verifies the selected installation and PR, and adds the sandbox to the local allowlist. It leaves GitHub comments untouched. Run the synthetic publication smoke test with:

```powershell
uv run --no-sync reviewpilot-worker --repository AryanCodes352/reviewpilot-sandbox --pr 1 --synthetic-cart --publish --enqueue
```

The worker posts a COMMENT review bound to the live head and maintains one marked summary. It offers the integer-zero suggestion for the verified synthetic empty-cart regression. It shows other reviewed corrections as prose when it has no verified replacement. The sandbox smoke test uses scripted responses and makes no model calls.

As a repository admin or maintainer, reply under the App's inline comment with the exact command `@<app-slug> explain` or `@<app-slug> fix`. Use `@<app-slug> review` in the PR conversation for an explicit rerun. To collect these commands without exposing a webhook endpoint, run the same worker command with `--poll-comments` in place of `--enqueue`. With webhooks configured, signed deliveries use the same queue. The worker confirms the current GitHub author and role before reacting to a command.

For a dead job, use `--publish --replay <job-uuid>` on the same sandbox PR. A lost response first triggers marker reconciliation. If the remote outcome is still ambiguous, the worker preserves that state and does not repeat the create request. GitHub binds inline reviews to a commit. Summary and reply endpoints have no atomic head precondition, so the worker rechecks the head, base, and installation immediately before writing.
