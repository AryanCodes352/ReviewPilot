# Architecture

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
