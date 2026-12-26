from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from reviewpilot.github.client import Repository
from reviewpilot.storage import deliveries, jobs, pr_leases, publications, repositories, threads

LEASE = timedelta(seconds=90)
MAX_ATTEMPTS = 5


class LeaseLost(Exception):
    pass


@dataclass(frozen=True)
class Job:
    id: UUID
    generation: int
    attempts: int
    kind: str
    repository: Repository
    number: int
    source_delivery_id: str
    source_comment_id: int | None
    root_comment_id: int | None
    command_user_id: int | None
    command_login: str | None


def scoped(table, job: Job):
    return (
        table.c.installation_id == job.repository.installation_id,
        table.c.repo_id == job.repository.repo_id,
        table.c.pr_number == job.number,
    )


class Queue:
    def __init__(self, engine):
        self.engine = engine

    def claim(self, repo_id: int, installation_id: int, number: int | None = None) -> Job | None:
        now = sa.func.statement_timestamp()
        due = sa.or_(
            sa.and_(jobs.c.state.in_(("queued", "retry")), jobs.c.run_after <= now),
            sa.and_(jobs.c.state == "leased", jobs.c.lease_until <= now),
        )
        scope = [jobs.c.repo_id == repo_id, jobs.c.installation_id == installation_id]
        if number is not None:
            scope.append(jobs.c.pr_number == number)
        with self.engine.begin() as conn:
            repo = (
                conn.execute(
                    sa.select(repositories).where(
                        repositories.c.repo_id == repo_id,
                        repositories.c.installation_id == installation_id,
                        repositories.c.enabled.is_(True),
                        repositories.c.public.is_(True),
                    )
                )
                .mappings()
                .one_or_none()
            )
            if not repo:
                return None
            conn.execute(
                jobs.update()
                .where(
                    *scope,
                    due,
                    jobs.c.attempts >= MAX_ATTEMPTS,
                )
                .values(state="dead", lease_until=None, last_error="attempts_exhausted")
            )
            pending = (
                conn.execute(
                    sa.select(jobs)
                    .where(
                        *scope,
                        due,
                        jobs.c.attempts < MAX_ATTEMPTS,
                    )
                    .order_by(jobs.c.run_after, jobs.c.id)
                    .limit(16)
                    .with_for_update(skip_locked=True)
                )
                .mappings()
                .all()
            )
            for item in pending:
                number = item["pr_number"]
                generation = item["generation"] + 1
                lock = insert(pr_leases).values(
                    installation_id=installation_id,
                    repo_id=repo_id,
                    pr_number=number,
                    job_id=item["id"],
                    generation=generation,
                    expires_at=now + LEASE,
                )
                acquired = conn.scalar(
                    lock.on_conflict_do_update(
                        index_elements=list(pr_leases.primary_key.columns),
                        set_={
                            "job_id": item["id"],
                            "generation": generation,
                            "expires_at": now + LEASE,
                        },
                        where=pr_leases.c.expires_at <= now,
                    ).returning(pr_leases.c.job_id)
                )
                if not acquired:
                    continue
                attempts = item["attempts"] + 1
                conn.execute(
                    jobs.update()
                    .where(jobs.c.id == item["id"])
                    .values(
                        generation=generation,
                        attempts=attempts,
                        state="leased",
                        lease_until=now + LEASE,
                    )
                )
                return Job(
                    item["id"],
                    generation,
                    attempts,
                    item["kind"],
                    Repository(
                        repo_id,
                        installation_id,
                        repo["owner"],
                        repo["name"],
                        repo["hosted_ai_allowed"],
                    ),
                    number,
                    item["source_delivery_id"],
                    item["source_comment_id"],
                    item["root_comment_id"],
                    item["command_user_id"],
                    item["command_login"],
                )
        return None

    def _owns(self, conn, job: Job):
        current = conn.scalar(
            sa.select(jobs.c.id)
            .where(
                jobs.c.id == job.id,
                jobs.c.generation == job.generation,
                jobs.c.state == "leased",
                jobs.c.lease_until > sa.func.statement_timestamp(),
            )
            .with_for_update()
        )
        if not current:
            raise LeaseLost()

    def assert_current(self, job: Job):
        with self.engine.begin() as conn:
            self._owns(conn, job)
            current = conn.scalar(
                sa.select(repositories.c.repo_id).where(
                    repositories.c.repo_id == job.repository.repo_id,
                    repositories.c.installation_id == job.repository.installation_id,
                    repositories.c.enabled.is_(True),
                    repositories.c.public.is_(True),
                    repositories.c.owner == job.repository.owner,
                    repositories.c.name == job.repository.name,
                )
            )
            if not current:
                raise LeaseLost()

    def refresh(self, job: Job):
        with self.engine.begin() as conn:
            self._owns(conn, job)
            expiry = sa.func.statement_timestamp() + LEASE
            result = conn.execute(
                pr_leases.update()
                .where(
                    *scoped(pr_leases, job),
                    pr_leases.c.job_id == job.id,
                    pr_leases.c.generation == job.generation,
                )
                .values(expires_at=expiry)
            )
            if result.rowcount != 1:
                raise LeaseLost()
            conn.execute(jobs.update().where(jobs.c.id == job.id).values(lease_until=expiry))

    def finish(self, job: Job, state: str, error=None, seconds=0, *, refresh_pr=False, defer=False):
        with self.engine.begin() as conn:
            self._owns(conn, job)
            conn.execute(
                jobs.update()
                .where(jobs.c.id == job.id)
                .values(
                    state=state,
                    last_error=error,
                    lease_until=None,
                    run_after=sa.func.statement_timestamp() + timedelta(seconds=seconds),
                    attempts=jobs.c.attempts - int(defer),
                )
            )
            conn.execute(
                pr_leases.delete().where(
                    *scoped(pr_leases, job),
                    pr_leases.c.job_id == job.id,
                    pr_leases.c.generation == job.generation,
                )
            )
            if refresh_pr:
                conn.execute(
                    insert(jobs)
                    .values(
                        id=uuid4(),
                        kind="review_pr",
                        installation_id=job.repository.installation_id,
                        repo_id=job.repository.repo_id,
                        pr_number=job.number,
                        source_delivery_id=job.source_delivery_id,
                        state="queued",
                        run_after=sa.func.statement_timestamp(),
                    )
                    .on_conflict_do_nothing()
                )

    def intents(self, job: Job):
        with self.engine.connect() as conn:
            return (
                conn.execute(
                    sa.select(publications)
                    .where(
                        publications.c.job_id == job.id,
                    )
                    .order_by(publications.c.kind)
                )
                .mappings()
                .all()
            )

    def stage(self, job: Job, plans: list[dict]):
        if not plans:
            return
        with self.engine.begin() as conn:
            self._owns(conn, job)
            conn.execute(
                insert(publications)
                .values([dict(plan, job_id=job.id, state="planned") for plan in plans])
                .on_conflict_do_nothing()
            )

    def update_intent(self, job: Job, key: str, state: str, *, roots=(), **changes):
        with self.engine.begin() as conn:
            self._owns(conn, job)
            conn.execute(
                publications.update()
                .where(
                    publications.c.key == key,
                    publications.c.job_id == job.id,
                )
                .values(state=state, **changes)
            )
            for root in roots:
                conn.execute(
                    insert(threads)
                    .values(
                        root_id=root["id"],
                        installation_id=job.repository.installation_id,
                        repo_id=job.repository.repo_id,
                        pr_number=job.number,
                        head=root["head"],
                        fingerprint=root["data"]["fingerprint"],
                        data=root["data"],
                    )
                    .on_conflict_do_nothing()
                )

    def root(self, job: Job):
        with self.engine.connect() as conn:
            return (
                conn.execute(
                    sa.select(threads).where(
                        *scoped(threads, job),
                        threads.c.root_id == job.root_comment_id,
                    )
                )
                .mappings()
                .one_or_none()
            )

    def previous_threads(self, job: Job):
        with self.engine.connect() as conn:
            confirmed = (
                conn.execute(
                    sa.select(threads.c.fingerprint).where(
                        *scoped(threads, job),
                    )
                )
                .scalars()
                .all()
            )
            unknown = conn.scalars(
                sa.select(publications.c.payload)
                .join(
                    jobs,
                    publications.c.job_id == jobs.c.id,
                )
                .where(
                    *scoped(jobs, job),
                    publications.c.kind == "review",
                    publications.c.state == "sending",
                )
            )
            return confirmed + [data["fingerprint"] for row in unknown for data in row["inline"]]

    def another_summary_pending(self, job: Job, key: str) -> bool:
        with self.engine.connect() as conn:
            return (
                conn.scalar(
                    sa.select(publications.c.key)
                    .join(
                        jobs,
                        publications.c.job_id == jobs.c.id,
                    )
                    .where(
                        *scoped(jobs, job),
                        publications.c.kind == "summary",
                        publications.c.state == "sending",
                        publications.c.key != key,
                    )
                    .limit(1)
                )
                is not None
            )

    def replies_at_limit(self, job: Job) -> bool:
        with self.engine.connect() as conn:
            return (
                conn.scalar(
                    sa.select(sa.func.count())
                    .select_from(jobs)
                    .where(
                        *scoped(jobs, job),
                        jobs.c.root_comment_id == job.root_comment_id,
                        jobs.c.command_user_id == job.command_user_id,
                        jobs.c.kind == job.kind,
                        jobs.c.state == "done",
                        jobs.c.run_after > (sa.func.statement_timestamp() - timedelta(minutes=1)),
                    )
                )
                >= 3
            )

    def replay(self, repository: Repository, number: int, job_id: UUID) -> bool:
        with self.engine.begin() as conn:
            return (
                conn.scalar(
                    jobs.update()
                    .where(
                        jobs.c.id == job_id,
                        jobs.c.repo_id == repository.repo_id,
                        jobs.c.installation_id == repository.installation_id,
                        jobs.c.pr_number == number,
                        jobs.c.state == "dead",
                    )
                    .values(
                        attempts=0,
                        state="retry",
                        last_error=None,
                        run_after=sa.func.statement_timestamp(),
                    )
                    .returning(jobs.c.id)
                )
                is not None
            )

    def summary_id(self, job: Job):
        with self.engine.connect() as conn:
            return conn.scalar(
                sa.select(publications.c.remote_id)
                .join(
                    jobs,
                    publications.c.job_id == jobs.c.id,
                )
                .where(
                    *scoped(jobs, job),
                    publications.c.kind == "summary",
                    publications.c.state == "done",
                )
                .order_by(jobs.c.run_after.desc())
                .limit(1)
            )

    def enqueue(
        self, repository: Repository, number: int, *, comment=None, command=None, root=None
    ):
        """Queue a sandbox poll or explicit local replay through the same durable worker."""
        delivery_id = (
            f"poll-{repository.installation_id}-{repository.repo_id}-{comment['id']}"
            if comment
            else f"local-{uuid4()}"
        )
        with self.engine.begin() as conn:
            acknowledged = conn.scalar(
                insert(deliveries)
                .values(
                    delivery_id=delivery_id,
                    installation_id=repository.installation_id,
                    repo_id=repository.repo_id,
                    event="local_sandbox",
                    outcome="queued",
                )
                .on_conflict_do_nothing()
                .returning(deliveries.c.delivery_id)
            )
            if not acknowledged:
                return None
            return conn.scalar(
                insert(jobs)
                .values(
                    id=uuid4(),
                    kind=command or "review_pr",
                    installation_id=repository.installation_id,
                    repo_id=repository.repo_id,
                    pr_number=number,
                    source_delivery_id=delivery_id,
                    state="queued",
                    run_after=sa.func.statement_timestamp(),
                    source_comment_id=comment["id"] if comment else None,
                    root_comment_id=root,
                    command_user_id=comment["user"]["id"] if comment else None,
                    command_login=comment["user"]["login"] if comment else None,
                )
                .on_conflict_do_nothing()
                .returning(jobs.c.id)
            )
