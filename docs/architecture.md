# Architecture

```mermaid
flowchart LR
    GH[GitHub App] -->|Signed HTTPS event| API[FastAPI webhook]
    API -->|Delivery and job transaction| DB[(PostgreSQL)]
    DB -->|Leased job| W[Local worker]
    W -->|Read current PR and blobs| GH
    W --> CTX[Diff maps and Python AST]
    CTX --> RULE[Deterministic observations]
    RULE -->|Approved public source| MODEL[Optional Groq Free review and critique]
    RULE -->|Local run| GATE[Evidence and location validation]
    MODEL --> GATE
    GATE --> DB
    DB -->|Reconcile and recheck revision| W
    W -->|COMMENT review, sticky summary, thread replies| GH
```

The live sandbox smoke test used scripted model responses. The optional Groq
adapter requires an explicitly approved public repository, a verified Free account,
and the local GPT-OSS tokenizer. The model receives no GitHub token or tools.
Requests are bounded by per-stage token limits and a shared local quota ledger.

The worker uses a 90-second lease refreshed every 30 seconds. A publication intent
is stored before each remote write. Markers and App authorship let the worker
reconcile an accepted write after a lost response. GitHub binds an inline review
to its commit. Summary and reply APIs have no atomic head precondition, so a push
between the last recheck and the write remains a race.
