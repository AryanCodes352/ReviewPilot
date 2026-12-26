from datetime import timedelta
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.engine import Engine

from reviewpilot.events import Delivery

metadata = sa.MetaData()

sa.Table(
    "calls",
    metadata,
    sa.Column("id", sa.BigInteger, primary_key=True),
    sa.Column("started", sa.Double, nullable=False),
    sa.Column("lease", sa.Double, nullable=False),
    sa.Column("input", sa.Integer, nullable=False),
    sa.Column("output", sa.Integer, nullable=False),
)

sa.Table(
    "remote_quota",
    metadata,
    sa.Column("name", sa.Text, primary_key=True),
    sa.Column("remaining", sa.Integer, nullable=False),
    sa.Column("reset", sa.Double, nullable=False),
)

webhook_retries = sa.Table(
    "webhook_retries",
    metadata,
    sa.Column("delivery_id", sa.String(128), primary_key=True),
    sa.Column("reserved_until", sa.DateTime(timezone=True), nullable=False),
    sa.Column("attempts", sa.Integer, nullable=False),
)

repositories = sa.Table(
    "repositories",
    metadata,
    sa.Column("repo_id", sa.BigInteger, primary_key=True, autoincrement=False),
    sa.Column("installation_id", sa.BigInteger, nullable=False, index=True),
    sa.Column("owner", sa.String(100), nullable=False),
    sa.Column("name", sa.String(100), nullable=False),
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("public", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("hosted_ai_allowed", sa.Boolean, nullable=False, server_default=sa.false()),
)

deliveries = sa.Table(
    "deliveries",
    metadata,
    sa.Column("delivery_id", sa.String(128), primary_key=True),
    sa.Column("installation_id", sa.BigInteger),
    sa.Column("repo_id", sa.BigInteger),
    sa.Column("event", sa.String(64), nullable=False),
    sa.Column("action", sa.String(64)),
    sa.Column(
        "received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    ),
    sa.Column("outcome", sa.String(32), nullable=False),
)

pull_requests = sa.Table(
    "pull_requests",
    metadata,
    sa.Column("repo_id", sa.ForeignKey("repositories.repo_id"), primary_key=True),
    sa.Column("number", sa.Integer, primary_key=True),
    sa.Column("last_event_at", sa.DateTime(timezone=True), nullable=False),
)

jobs = sa.Table(
    "jobs",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("kind", sa.String(32), nullable=False),
    sa.Column("installation_id", sa.BigInteger, nullable=False),
    sa.Column("repo_id", sa.ForeignKey("repositories.repo_id"), nullable=False),
    sa.Column("pr_number", sa.Integer, nullable=False),
    sa.Column("source_delivery_id", sa.ForeignKey("deliveries.delivery_id"), nullable=False),
    sa.Column("state", sa.String(16), nullable=False),
    sa.Column("run_after", sa.DateTime(timezone=True), nullable=False),
    sa.Column("lease_until", sa.DateTime(timezone=True)),
    sa.Column("generation", sa.Integer, nullable=False, server_default="0"),
    sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("last_error", sa.String(64)),
    sa.Column("source_comment_id", sa.BigInteger),
    sa.Column("root_comment_id", sa.BigInteger),
    sa.Column("command_user_id", sa.BigInteger),
    sa.Column("command_login", sa.String(100)),
)

sa.Index("ix_jobs_ready", jobs.c.state, jobs.c.run_after)
sa.Index(
    "uq_jobs_queued_pr",
    jobs.c.installation_id,
    jobs.c.repo_id,
    jobs.c.pr_number,
    jobs.c.kind,
    unique=True,
    postgresql_where=(jobs.c.state == "queued") & (jobs.c.kind == "review_pr"),
)
sa.Index(
    "uq_jobs_source_comment",
    jobs.c.installation_id,
    jobs.c.repo_id,
    jobs.c.kind,
    jobs.c.source_comment_id,
    unique=True,
)

pr_leases = sa.Table(
    "pr_leases",
    metadata,
    sa.Column("installation_id", sa.BigInteger, primary_key=True),
    sa.Column("repo_id", sa.BigInteger, primary_key=True),
    sa.Column("pr_number", sa.Integer, primary_key=True),
    sa.Column("job_id", sa.Uuid, nullable=False),
    sa.Column("generation", sa.Integer, nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
)

publications = sa.Table(
    "publications",
    metadata,
    sa.Column("key", sa.String(96), primary_key=True),
    sa.Column("job_id", sa.ForeignKey("jobs.id"), nullable=False, index=True),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("head", sa.String(64), nullable=False),
    sa.Column("base", sa.String(64), nullable=False),
    sa.Column("state", sa.String(16), nullable=False),
    sa.Column("payload", JSONB, nullable=False),
    sa.Column("remote_id", sa.BigInteger),
)

threads = sa.Table(
    "review_threads",
    metadata,
    sa.Column("root_id", sa.BigInteger, primary_key=True, autoincrement=False),
    sa.Column("installation_id", sa.BigInteger, nullable=False),
    sa.Column("repo_id", sa.BigInteger, nullable=False),
    sa.Column("pr_number", sa.Integer, nullable=False),
    sa.Column("fingerprint", sa.String(64), nullable=False),
    sa.Column("head", sa.String(64), nullable=False),
    sa.Column("data", JSONB, nullable=False),
    sa.Column("resolved", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("resolution_at", sa.DateTime(timezone=True)),
    sa.UniqueConstraint(
        "installation_id",
        "repo_id",
        "pr_number",
        "fingerprint",
        name="uq_review_thread_fingerprint",
    ),
)


def _remove_repositories(conn: sa.Connection, delivery: Delivery) -> str:
    scope = repositories.c.installation_id == delivery.installation_id
    if delivery.action == "removed":
        scope &= repositories.c.repo_id.in_(delivery.removed_repo_ids)
    removed = (
        conn.execute(
            repositories.update()
            .where(scope)
            .values(enabled=False)
            .returning(repositories.c.repo_id)
        )
        .scalars()
        .all()
    )
    conn.execute(
        jobs.update()
        .where(
            jobs.c.installation_id == delivery.installation_id,
            jobs.c.repo_id.in_(removed),
            jobs.c.state == "queued",
        )
        .values(state="cancelled")
    )
    return "repositories_disabled" if removed else "ignored"


def _route_pull_request(conn: sa.Connection, delivery: Delivery) -> str:
    scope = (
        repositories.c.repo_id == delivery.repo_id,
        repositories.c.installation_id == delivery.installation_id,
        repositories.c.enabled.is_(True),
        repositories.c.public.is_(True),
    )
    if conn.scalar(sa.select(repositories.c.repo_id).where(*scope).with_for_update()) is None:
        return "repository_not_approved"
    if delivery.private:
        return "repository_not_approved"
    if delivery.command:
        if delivery.command in {"resolved", "unresolved"}:
            event_at = delivery.updated_at or sa.func.statement_timestamp()
            conn.execute(
                threads.update()
                .where(
                    threads.c.installation_id == delivery.installation_id,
                    threads.c.repo_id == delivery.repo_id,
                    threads.c.pr_number == delivery.pr_number,
                    threads.c.root_id == delivery.root_comment_id,
                    sa.or_(threads.c.resolution_at.is_(None), threads.c.resolution_at <= event_at),
                )
                .values(resolved=delivery.command == "resolved", resolution_at=event_at)
            )
            return "thread_status"
        command = insert(jobs).values(
            id=uuid4(),
            kind=delivery.command,
            installation_id=delivery.installation_id,
            repo_id=delivery.repo_id,
            pr_number=delivery.pr_number,
            source_delivery_id=delivery.delivery_id,
            state="queued",
            run_after=sa.func.statement_timestamp(),
            source_comment_id=delivery.comment_id,
            root_comment_id=delivery.root_comment_id,
            command_user_id=delivery.command_user_id,
            command_login=delivery.command_login,
        )
        return (
            "queued"
            if conn.scalar(command.on_conflict_do_nothing().returning(jobs.c.id))
            else "duplicate_command"
        )

    pr = insert(pull_requests).values(
        repo_id=delivery.repo_id, number=delivery.pr_number, last_event_at=delivery.updated_at
    )
    accepted_at = conn.scalar(
        pr.on_conflict_do_update(
            index_elements=[pull_requests.c.repo_id, pull_requests.c.number],
            set_={"last_event_at": pr.excluded.last_event_at},
            where=pull_requests.c.last_event_at <= pr.excluded.last_event_at,
        ).returning(pull_requests.c.last_event_at)
    )
    if accepted_at is None:
        return "stale"

    pending_scope = (
        jobs.c.installation_id == delivery.installation_id,
        jobs.c.repo_id == delivery.repo_id,
        jobs.c.pr_number == delivery.pr_number,
        jobs.c.kind == "review_pr",
        jobs.c.state == "queued",
    )
    if delivery.action in {"closed", "converted_to_draft"}:
        conn.execute(jobs.update().where(*pending_scope).values(state="cancelled"))
        return "cancelled" if delivery.action == "closed" else "draft"
    if delivery.draft:
        return "draft"

    run_after = sa.func.statement_timestamp()
    if delivery.action == "synchronize":
        run_after = run_after + timedelta(seconds=10)
    existing = conn.execute(
        jobs.update()
        .where(*pending_scope)
        .values(run_after=sa.func.greatest(jobs.c.run_after, run_after))
    )
    if existing.rowcount:
        return "coalesced"
    conn.execute(
        jobs.insert().values(
            id=uuid4(),
            kind="review_pr",
            installation_id=delivery.installation_id,
            repo_id=delivery.repo_id,
            pr_number=delivery.pr_number,
            source_delivery_id=delivery.delivery_id,
            state="queued",
            run_after=run_after,
        )
    )
    return "queued"


def record_delivery(engine: Engine, delivery: Delivery) -> None:
    with engine.begin() as conn:
        receipt = insert(deliveries).values(
            delivery_id=delivery.delivery_id,
            installation_id=delivery.installation_id,
            repo_id=delivery.repo_id,
            event=delivery.event,
            action=delivery.action,
            outcome="ignored",
        )
        if (
            conn.scalar(receipt.on_conflict_do_nothing().returning(deliveries.c.delivery_id))
            is None
        ):
            return
        if delivery.removes_access:
            outcome = _remove_repositories(conn, delivery)
        elif delivery.pr_number is not None:
            outcome = _route_pull_request(conn, delivery)
        else:
            return
        conn.execute(
            deliveries.update()
            .where(deliveries.c.delivery_id == delivery.delivery_id)
            .values(outcome=outcome)
        )
