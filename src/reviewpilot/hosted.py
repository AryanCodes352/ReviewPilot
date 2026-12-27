"""Run one bounded queue worker inside the Render web service."""

import logging
import os
import re
import time
from base64 import b64decode
from datetime import UTC, datetime, timedelta
from threading import Condition, Event, Thread
from types import SimpleNamespace

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from reviewpilot.api import create_app
from reviewpilot.context.budget import offline_counter
from reviewpilot.events import approved_revision_pair
from reviewpilot.github.client import COMPONENT, GitHubApp, GitHubError, Repository
from reviewpilot.jobs.cli import analyzer
from reviewpilot.jobs.queue import Queue
from reviewpilot.jobs.recovery import recover_deliveries
from reviewpilot.jobs.worker import ReviewDeferred, Worker
from reviewpilot.review.diagnostics import SANDBOX_AI_RULES
from reviewpilot.review.engine import run_review
from reviewpilot.review.groq import GroqFreeProvider
from reviewpilot.review.quota import Limits, PostgresQuota
from reviewpilot.storage import repositories

logger = logging.getLogger(__name__)
DEFER_SECONDS = {
    "model_slot_busy": 180,
    "minute_quota": 65,
    "rate_limited": 120,
    "provider_quota": 900,
    "provider_cooldown": 900,
    "daily_quota": 3600,
    "quota_exhausted": 3600,
}


class HostedRunner:
    def __init__(self, engine, github_app, scope, number, worker):
        self.engine, self.github_app, self.scope, self.number = engine, github_app, scope, number
        self.worker = worker
        self.registered = Event()
        self.condition = Condition()
        self.deadline = 0.0
        self.next_recovery = 0.0
        self.recovery_due = False
        self.stopping = False

    def start(self):
        self.wake(recover=True)
        self.thread = Thread(target=self.run, name="reviewpilot-hosted-worker", daemon=True)
        self.thread.start()

    def stop(self):
        with self.condition:
            self.stopping = True
            self.condition.notify()
        self.thread.join(timeout=5)
        self.engine.dispose()

    def wake(self, *, recover=False):
        with self.condition:
            self.deadline = time.monotonic() + 150
            self.recovery_due |= recover
            self.condition.notify()

    def register(self):
        scope = self.scope
        repository_path = f"/repos/{scope.owner}/{scope.name}"
        installation = self.github_app.app_request("GET", repository_path + "/installation")
        github = self.github_app.repo(scope)
        details = github.api("GET", "")
        if (
            installation["id"] != scope.installation_id
            or installation["repository_selection"] != "selected"
            or installation.get("suspended_at")
            or details.get("id") != scope.repo_id
            or details.get("private") is not False
            or details.get("full_name", "").lower() != f"{scope.owner}/{scope.name}".lower()
        ):
            raise GitHubError(403)
        github.pull(self.number)
        with self.engine.begin() as connection:
            connection.execute(
                insert(repositories)
                .values(
                    repo_id=scope.repo_id,
                    installation_id=scope.installation_id,
                    owner=scope.owner,
                    name=scope.name,
                    public=True,
                    enabled=True,
                    hosted_ai_allowed=scope.hosted_ai_allowed,
                )
                .on_conflict_do_nothing()
            )
            connection.execute(
                sa.update(repositories)
                .where(
                    repositories.c.repo_id == scope.repo_id,
                    repositories.c.installation_id == scope.installation_id,
                    repositories.c.owner == scope.owner,
                    repositories.c.name == scope.name,
                    repositories.c.public.is_(True),
                    repositories.c.enabled.is_(True),
                )
                .values(hosted_ai_allowed=scope.hosted_ai_allowed)
            )
        self.registered.set()

    def run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.stopping or time.monotonic() < self.deadline)
                if self.stopping:
                    return
                recover = self.recovery_due and time.monotonic() >= self.next_recovery
            try:
                if not self.registered.is_set():
                    self.register()
                if recover:
                    with self.condition:
                        self.recovery_due = False
                    try:
                        count = recover_deliveries(
                            self.github_app, self.engine, self.scope, self.number
                        )
                        if self.scope.hosted_ai_allowed:
                            self.poll_approvals()
                        logger.info("Webhook redeliveries requested: %d", count)
                    except (GitHubError, sa.exc.SQLAlchemyError) as error:
                        with self.condition:
                            self.recovery_due = True
                            self.next_recovery = time.monotonic() + 30
                        logger.warning("Webhook recovery deferred (%s)", type(error).__name__)
                state = self.worker.run_once(
                    self.scope.repo_id, self.scope.installation_id, self.number
                )
                if state:
                    logger.info("Worker job state: %s", state)
                    continue
            except Exception as error:
                # Storage can sleep or hit its Free cap. Preserve leases and redact details.
                logger.warning("Hosted cycle interrupted (%s)", type(error).__name__)
            with self.condition:
                if not self.stopping:
                    self.condition.wait(timeout=10)

    def poll_approvals(self):
        """Recover recent approval comments without widening App webhook subscriptions."""
        github = self.github_app.repo(self.scope)
        since = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = github.api("GET", f"/issues/{self.number}/comments?per_page=30&since={since}")
        for item in rows[:30]:
            if (item.get("user") or {}).get("type") == "User" and approved_revision_pair(
                item.get("body") or ""
            ):
                self.worker.queue.enqueue(self.scope, self.number, comment=item, command="review")


def hosted_app():
    url = os.environ["REVIEWPILOT_DATABASE_URL"]
    db = sa.engine.make_url(url)
    if db.drivername != "postgresql+psycopg" or db.query.get("sslmode") != "verify-full":
        raise RuntimeError("Hosted database must use Psycopg and TLS verify-full")
    if os.environ.get("REVIEWPILOT_LOOPBACK_HTTP") == "1":
        raise RuntimeError("Hosted webhook requires HTTPS")
    token = os.environ["REVIEWPILOT_RECOVERY_TOKEN"]
    webhook_secret = os.environ["REVIEWPILOT_WEBHOOK_SECRET"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token) or (
        len(webhook_secret) < 32 or token == webhook_secret
    ):
        raise RuntimeError("Configure distinct strong webhook and recovery secrets")
    owner, name = os.environ["REVIEWPILOT_SANDBOX"].split("/")
    if name != "reviewpilot-sandbox" or not COMPONENT.fullmatch(owner) or owner in {".", ".."}:
        raise RuntimeError("Hosted scope must be an explicitly configured public sandbox")
    use_diagnostics = os.environ.get("REVIEWPILOT_DIAGNOSTICS") == "1"
    use_groq = os.environ.get("REVIEWPILOT_GROQ_FREE_VERIFIED") == "1"
    if use_groq and not use_diagnostics:
        raise RuntimeError("Hosted Groq is limited to diagnostic explanations")
    scope = Repository(
        int(os.environ["REVIEWPILOT_REPO_ID"]),
        int(os.environ["REVIEWPILOT_INSTALLATION_ID"]),
        owner,
        name,
        use_groq,
    )
    number = int(os.environ["REVIEWPILOT_PR_NUMBER"])
    if min(scope.repo_id, scope.installation_id, number) < 1:
        raise RuntimeError("Configure positive sandbox identifiers")
    app = GitHubApp(
        int(os.environ["REVIEWPILOT_GITHUB_APP_ID"]),
        b64decode(os.environ["REVIEWPILOT_GITHUB_APP_PEM_B64"], validate=True),
    )
    engine = sa.create_engine(
        url, pool_pre_ping=True, pool_size=2, max_overflow=0, connect_args={"connect_timeout": 5}
    )
    review = analyzer(
        SimpleNamespace(
            groq_free=False, synthetic_cart=not use_diagnostics, diagnostics=use_diagnostics
        )
    )
    if use_groq:
        provider = GroqFreeProvider(os.environ["GROQ_API_KEY"], verified_free_account=True)
        quota = PostgresQuota(
            engine, Limits(requests_minute=2, requests_day=12, tokens_minute=4000, tokens_day=12000)
        )
        counter = offline_counter()
        if counter.unit != "o200k_harmony":
            raise RuntimeError("Hosted Groq requires the pinned tokenizer vocabulary")

        def review(context, repository):
            report = run_review(
                context,
                provider,
                quota=quota,
                counter=counter,
                approved_public_source=repository.hosted_ai_allowed,
                mode="diagnostics_ai",
                diagnostic_rules=SANDBOX_AI_RULES,
                diagnostic_ai_rules=SANDBOX_AI_RULES,
            )
            if report.reason in DEFER_SECONDS:
                raise ReviewDeferred(report.reason, DEFER_SECONDS[report.reason])
            return report

    runner = HostedRunner(
        engine,
        app,
        scope,
        number,
        Worker(Queue(engine), app, review, require_review_approval=use_groq),
    )
    return create_app(url, webhook_secret, runner=runner, recovery_token=token)
