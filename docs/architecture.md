# Architecture

## Local Python candidate

```mermaid
flowchart LR
    SHA[Pinned base and head blobs] --> DIFF[Verified patch and dependency graph]
    DIFF --> STATIC[Ruff and Pyright diagnostics]
    DIFF --> PROOF[Bounded AST base and head comparison]
    PROOF -->|Unsupported or unchanged| ABSTAIN[Explicit abstention]
    PROOF -->|Same input introduces an exception| FINDING[Verified finding and repair guidance]
    STATIC -->|Prioritize matching locations| FINDING
    FINDING -->|Approved public sandbox only| GROQ[Groq chooses explanation order]
    FINDING --> WORKER[Sandbox worker]
    GROQ --> WORKER
    WORKER --> CHECK[Recheck patch, anchor and head before publication]
```

The cross-file verifier follows a direct import into an unchanged wrapper
with one return statement and a literal positional call. It applies the
base and head signatures and interprets a closed subset of AST operations on
primitive values. The same caller must complete on base and raise a new
`TypeError` on head. Receiver overrides, arbitrary calls, exception recovery,
dynamic imports and unresolved binding are outside this proof. The single-function
probe separately checks introduced arithmetic exceptions on bounded inputs.
Exact source evidence comes from the verified snapshots.

The model chooses whether the verified impact or root cause appears first in
the top finding. Its response schema has two values. The model cannot create
a finding, alter its evidence or repair, or veto a proof. This constrained use
was chosen because the archived critic accepted a helper-level claim whose
public caller compensated. The local worker exposes the candidate through
`--python`. Existing hosted settings and the legacy research arms are separate.

## Deployed preview

```mermaid
flowchart LR
    GH[GitHub App] -->|Signed HTTPS event| API[FastAPI on Render Free]
    S[Hourly GitHub Actions workflow] -->|Authenticated recovery request| API
    API -->|Bounded redelivery request| GH
    API -->|Delivery and job transaction| DB[(Neon PostgreSQL)]
    DB -->|Leased job| W[Local worker]
    W -->|Read current PR and blobs| GH
    W --> CTX[Diff maps, Python AST and dependency graph]
    CTX --> RULE[Ruff, optional Pyright, bounded AST probes]
    RULE -->|Approved public source| MODEL[Optional Groq Free review and critique]
    RULE -->|Local run| GATE[Evidence and location validation]
    MODEL --> GATE
    GATE --> DB
    DB -->|Reconcile and recheck revision| W
    W -->|COMMENT review, sticky summary, thread replies| GH
```

The detection changes in v0.3.0 are available locally. The deployed worker
continues to run the v0.2.0 scripted preview. The optional compact GPT-OSS
protocol transmits evidence identifiers and absolute line numbers, restores
the quotes locally, and validates both review and critique against the
submitted evidence. The probe interpreter accepts a narrow subset of primitive
expressions and statements. It never starts a repository program.

Render's in-process worker polls during a bounded activity window after startup,
signed intake, or an authenticated wake-up. Neon owns the job leases, retry
reservations, publication state, and Groq quota ledger across restarts. Local
development can still use the standalone worker and SQLite quota ledger.

The live sandbox smoke test used scripted model responses. The optional Groq
adapter requires an explicitly approved public repository, a verified Free account,
and the local GPT-OSS tokenizer. The model receives no GitHub token or tools.
Requests are bounded by per-stage token limits and a shared local quota ledger.

The worker uses a 90-second lease refreshed every 30 seconds. A publication intent
is stored before each remote write. Markers and App authorship let the worker
reconcile an accepted write after a lost response. GitHub binds an inline review
to its commit. Summary and reply APIs have no atomic head precondition, so a push
between the last recheck and the write remains a race.
