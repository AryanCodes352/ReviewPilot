from threading import Event
from types import SimpleNamespace

import pytest
from conftest import INSTALLATION_ID, REPO_ID, SECRET
from starlette.testclient import TestClient
from test_ingestion import pr, send

from reviewpilot.api import create_app
from reviewpilot.github.client import Repository
from reviewpilot.hosted import HostedRunner
from reviewpilot.jobs.queue import Queue
from reviewpilot.jobs.recovery import recover_deliveries
from reviewpilot.review.provider import ModelRequest, Usage
from reviewpilot.review.quota import Limits, PostgresQuota, QuotaError
from reviewpilot.storage import jobs


def test_hosted_comment_poll_picks_only_revision_approvals_without_duplicates(db):
    scope = Repository(REPO_ID, INSTALLATION_ID, "sandbox", "demo", True)
    queue = Queue(db)
    user = {"type": "User", "id": 31, "login": "maintainer"}
    approved = f"@reviewpilot review {'a' * 40} {'b' * 40}"

    def request(method, path):
        assert method == "GET" and path.startswith("/issues/7/comments?per_page=30&since=")
        return [
            {"id": 5, "user": user, "body": approved},
            {"id": 6, "user": user, "body": "@reviewpilot review"},
            {"id": 7, "user": dict(user, type="Bot"), "body": approved},
        ]

    app = SimpleNamespace(repo=lambda _scope: SimpleNamespace(api=request))
    runner = HostedRunner(db, app, scope, 7, SimpleNamespace(queue=queue))
    runner.poll_approvals()
    runner.poll_approvals()
    with db.connect() as connection:
        assert connection.execute(jobs.select()).mappings().one()["source_comment_id"] == 5


def test_postgres_quota_survives_worker_restart_and_persists_backpressure(db):
    now = [1000.0]
    request = ModelRequest("review", "", "", {}, 100, 100)
    quota = PostgresQuota(db, Limits(requests_day=1), clock=lambda: now[0])
    reservation = quota.reserve(request)
    restarted = PostgresQuota(db, quota.limits, clock=lambda: now[0])
    with pytest.raises(QuotaError, match="model_slot_busy"):
        restarted.reserve(request)
    restarted.settle(reservation, Usage(80, 20), {"retry-after": "12"}, "rate_limited")
    with pytest.raises(QuotaError, match="provider_cooldown"):
        quota.reserve(request)
    now[0] += 13
    with pytest.raises(QuotaError, match="daily_quota"):
        restarted.reserve(request)
    now[0] += 86_400
    assert restarted.reserve(request) != reservation


class GitHubHistory:
    def __init__(self):
        self.replays = []

    def app_request(self, method, path):
        if path.endswith("?per_page=100"):
            base = {
                "event": "pull_request",
                "repository_id": REPO_ID,
                "installation_id": INSTALLATION_ID,
                "status_code": 500,
                "status": "failed",
            }
            return [
                dict(base, id=9, guid="missed"),
                dict(base, id=8, guid="done", status="OK", status_code=202),
                dict(base, id=7, guid="done"),
                dict(base, id=6, guid="out-of-scope"),
                dict(base, id=5, guid="signature-failure", status_code=401),
            ]
        if method == "POST":
            self.replays.append(path)
            return None
        payload = pr()
        if path.endswith("/6"):
            payload["number"] = payload["pull_request"]["number"] = 8
        return {"request": {"payload": payload}}


def test_recovery_replays_only_missed_scoped_delivery_once(db):
    github = GitHubHistory()
    repo = Repository(REPO_ID, INSTALLATION_ID, "sandbox", "demo")
    assert recover_deliveries(github, db, repo, 7) == 1
    assert recover_deliveries(github, db, repo, 7) == 0
    assert github.replays == ["/app/hook/deliveries/9/attempts"]


class Runner:
    def __init__(self):
        self.registered = Event()
        self.wakes = []

    def start(self):
        pass

    def stop(self):
        pass

    def wake(self, *, recover=False):
        self.wakes.append(recover)


def test_recovery_requires_auth_and_unready_webhook_can_be_redelivered(db, database_url):
    runner = Runner()
    token = "fixture-recovery-token"
    app = create_app(database_url, SECRET, runner=runner, recovery_token=token)
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503
        assert send(client, pr()).status_code == 503
        assert client.post("/ops/recover").status_code == 401
        assert (
            client.post("/ops/recover", headers={"Authorization": f"Bearer {token}"}).status_code
            == 202
        )
        runner.registered.set()
        assert client.get("/readyz").status_code == 200
        assert send(client, pr()).status_code == 202
        assert runner.wakes == [False, True, False]
