import hmac
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from conftest import INSTALLATION_ID, REPO_ID, SECRET
from sqlalchemy import func, select, text
from starlette.testclient import TestClient

from reviewpilot.api import create_app
from reviewpilot.storage import deliveries, jobs, repositories

WEBHOOK = "/webhooks/github"


def pr(action="opened", *, draft=False, updated_at="2026-12-24T00:00:00Z"):
    return {
        "action": action,
        "number": 7,
        "installation": {"id": INSTALLATION_ID},
        "repository": {"id": REPO_ID, "private": False},
        "pull_request": {
            "number": 7,
            "draft": draft,
            "updated_at": updated_at,
            "head": {"sha": "a" * 40},
            "body": "Private fixture text that shouldn't be persisted.",
        },
    }


def signed_headers(body, delivery="delivery-1", event="pull_request"):
    signature = hmac.new(SECRET.encode(), body, "sha256").hexdigest()
    return {
        "X-Hub-Signature-256": f"sha256={signature}",
        "X-GitHub-Delivery": delivery,
        "X-GitHub-Event": event,
        "Content-Type": "application/json",
    }


def send(client, payload, delivery="delivery-1", event="pull_request"):
    body = json.dumps(payload).encode()
    return client.post(WEBHOOK, content=body, headers=signed_headers(body, delivery, event))


def rows(db, table):
    with db.connect() as connection:
        return connection.execute(select(table)).mappings().all()


def test_signed_delivery_is_acknowledged_once_and_survives_restart(db, database_url):
    with TestClient(create_app(database_url, SECRET), base_url="https://testserver") as initial:
        assert send(initial, pr()).status_code == 202
    (original_job,) = rows(db, jobs)
    assert original_job["state"] == "queued"
    assert original_job["kind"] == "review_pr"
    assert original_job["source_delivery_id"] == "delivery-1"
    assert original_job["pr_number"] == 7
    assert original_job["repo_id"] == REPO_ID
    assert original_job["installation_id"] == INSTALLATION_ID

    with TestClient(create_app(database_url, SECRET), base_url="https://testserver") as restarted:
        assert send(restarted, pr()).status_code == 202

    assert rows(db, jobs) == [original_job]
    (receipt,) = rows(db, deliveries)
    assert receipt["outcome"] == "queued"
    assert receipt["received_at"].utcoffset() == timedelta(0)
    assert "body" not in receipt and "payload" not in receipt


def test_concurrent_redeliveries_enqueue_once(client, db):
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(lambda _: send(client, pr()), range(8)))
    assert [response.status_code for response in responses] == [202] * 8
    assert len(rows(db, jobs)) == len(rows(db, deliveries)) == 1


@pytest.mark.parametrize("signature", [None, "bad", "sha256=" + "0" * 64, "sha256=é"])
def test_invalid_signature_is_rejected_before_json(client, db, signature):
    body = b"malformed JSON"
    headers = signed_headers(body)
    if signature is None:
        del headers["X-Hub-Signature-256"]
    else:
        headers["X-Hub-Signature-256"] = signature.encode("latin-1")
    response = client.post(WEBHOOK, content=body, headers=headers)
    assert response.status_code == 401
    assert rows(db, deliveries) == rows(db, jobs) == []


def test_raw_body_tampering_invalidates_signature(client, db):
    body = json.dumps(pr()).encode()
    response = client.post(WEBHOOK, content=body + b"\n", headers=signed_headers(body))
    assert response.status_code == 401
    assert rows(db, deliveries) == []


def test_signed_invalid_json_is_rejected(client, db):
    body = b"{invalid"
    assert client.post(WEBHOOK, content=body, headers=signed_headers(body)).status_code == 400
    assert rows(db, deliveries) == []


@pytest.mark.parametrize("field", ["installation", "repository", "pull_request", "number"])
def test_missing_required_pr_fields_are_rejected(client, db, field):
    payload = pr()
    del payload[field]
    assert send(client, payload).status_code == 400
    assert rows(db, deliveries) == []


def test_mismatched_pull_request_numbers_are_rejected(client, db):
    payload = pr()
    payload["number"] = 8
    assert send(client, payload).status_code == 400
    assert rows(db, deliveries) == []


@pytest.mark.parametrize("scope", ["unknown_repo", "wrong_installation", "private", "disabled"])
def test_only_approved_public_installation_can_enqueue(client, db, scope):
    payload = pr()
    if scope == "unknown_repo":
        payload["repository"]["id"] += 1
    elif scope == "wrong_installation":
        payload["installation"]["id"] += 1
    elif scope == "private":
        payload["repository"]["private"] = True
    else:
        with db.begin() as connection:
            connection.execute(repositories.update().values(enabled=False))
    assert send(client, payload).status_code == 202
    assert rows(db, jobs) == []
    assert rows(db, deliveries)[0]["outcome"] == "repository_not_approved"


def test_draft_is_skipped_then_ready_review_enqueues(client, db):
    assert send(client, pr(draft=True)).status_code == 202
    assert rows(db, jobs) == []
    assert rows(db, deliveries)[0]["outcome"] == "draft"
    assert send(client, pr("ready_for_review"), "ready").status_code == 202
    assert len(rows(db, jobs)) == 1


def test_draft_conversion_and_close_cancel_queued_work(client, db):
    for index, action in enumerate(
        ("opened", "converted_to_draft", "ready_for_review", "closed", "reopened")
    ):
        payload = pr(action, draft=action == "converted_to_draft")
        assert send(client, payload, f"delivery-{index}").status_code == 202
    assert sorted(row["state"] for row in rows(db, jobs)) == ["cancelled", "cancelled", "queued"]


def test_synchronize_coalesces_and_reschedules_without_using_head(client, db):
    assert send(client, pr()).status_code == 202
    (original,) = rows(db, jobs)
    assert send(client, pr("synchronize"), "push-1").status_code == 202
    (first_push,) = rows(db, jobs)
    assert first_push["run_after"] >= original["run_after"] + timedelta(seconds=10)
    second_push_payload = pr("synchronize")
    second_push_payload["pull_request"]["head"]["sha"] = "b" * 40
    assert send(client, second_push_payload, "push-2").status_code == 202
    (second_push,) = rows(db, jobs)
    assert second_push["id"] == original["id"]
    assert second_push["run_after"] >= first_push["run_after"]
    assert {row["outcome"] for row in rows(db, deliveries)} == {"queued", "coalesced"}


def test_delayed_close_cannot_cancel_newer_ready_event(client, db):
    ready = pr("ready_for_review", updated_at="2026-12-24T00:00:01Z")
    assert send(client, ready, "ready").status_code == 202
    assert send(client, pr("closed"), "late-close").status_code == 202
    assert rows(db, jobs)[0]["state"] == "queued"
    outcomes = {row["delivery_id"]: row["outcome"] for row in rows(db, deliveries)}
    assert outcomes == {"ready": "queued", "late-close": "stale"}


@pytest.mark.parametrize(
    ("event", "action"), [("installation", "deleted"), ("installation_repositories", "removed")]
)
def test_removal_disables_repo_and_cancels_jobs(client, db, event, action):
    assert send(client, pr()).status_code == 202
    payload = {
        "action": action,
        "installation": {"id": INSTALLATION_ID},
        "repositories_removed": [{"id": REPO_ID}],
    }
    assert send(client, payload, "removal", event).status_code == 202
    assert send(client, pr("synchronize"), "after-removal").status_code == 202
    assert not rows(db, repositories)[0]["enabled"]
    assert [row["state"] for row in rows(db, jobs)] == ["cancelled"]


@pytest.mark.parametrize("event", ["ping", "issue_comment", "pull_request_review_comment"])
def test_other_event_types_are_recorded_without_work(client, db, event):
    assert send(client, {"action": "created"}, event=event).status_code == 202
    assert rows(db, jobs) == []
    assert rows(db, deliveries)[0]["outcome"] == "ignored"


def test_body_limit_checks_declared_and_streamed_sizes(database_url, db):
    with TestClient(
        create_app(database_url, SECRET, max_body_bytes=12), base_url="https://testserver"
    ) as client:
        body = b'{"data":"01234567890"}'
        for content in (body, iter([body[:10], body[10:]])):
            assert (
                client.post(WEBHOOK, content=content, headers=signed_headers(body)).status_code
                == 413
            )
    assert rows(db, deliveries) == []


def test_http_requires_explicit_loopback_mode(database_url, db):
    for allowed, host, status in (
        (False, "127.0.0.1", 400),
        (True, "10.0.0.1", 400),
        (True, "127.0.0.1", 202),
    ):
        with TestClient(
            create_app(database_url, SECRET, allow_loopback_http=allowed),
            base_url="http://testserver",
            client=(host, 50000),
        ) as client:
            assert client.get("/healthz").json() == {"status": "ok"}
            assert send(client, pr()).status_code == status
    assert len(rows(db, deliveries)) == 1


def test_failed_commit_returns_503_and_redelivery_recovers(client, db, caplog):
    with db.begin() as conn:
        conn.execute(
            text("""
            CREATE FUNCTION reject_job_commit() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'fixture commit failure';
            END
            $$
        """)
        )
        conn.execute(
            text("""
            CREATE CONSTRAINT TRIGGER fail_job_commit AFTER INSERT ON jobs
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION reject_job_commit()
        """)
        )
    try:
        assert send(client, pr()).status_code == 503
        assert rows(db, deliveries) == rows(db, jobs) == []
        assert "Webhook storage failure delivery=delivery-1" in caplog.text
        assert "fixture commit failure" not in caplog.text
    finally:
        with db.begin() as conn:
            conn.execute(text("DROP TRIGGER fail_job_commit ON jobs"))
            conn.execute(text("DROP FUNCTION reject_job_commit()"))
    assert send(client, pr()).status_code == 202
    with db.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(jobs)) == 1
