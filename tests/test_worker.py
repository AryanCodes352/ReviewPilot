from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
import sqlalchemy as sa
from conftest import INSTALLATION_ID, REPO_ID
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from test_context import FixtureSource
from test_ingestion import pr, send
from test_python_review import BASE as AMOUNT_BASE
from test_python_review import CALLER, PATH

from reviewpilot.context.diff import parse_patch
from reviewpilot.context.source import FileChange, local_patch
from reviewpilot.github.client import GitHubApp, GitHubError, Pull, Repository
from reviewpilot.github.render import suggestion
from reviewpilot.jobs.queue import LeaseLost, Queue
from reviewpilot.jobs.worker import Worker
from reviewpilot.review.engine import run_review
from reviewpilot.review.fixture import FAKE_COUNTER, CartFixture, fake_fixture_provider
from reviewpilot.review.provider import FakeProvider, ModelResponse, Usage
from reviewpilot.storage import jobs, pr_leases, publications, threads

HEAD, BASE = "a" * 40, "b" * 40
SCOPE = Repository(REPO_ID, INSTALLATION_ID, "sandbox", "demo")
FIXTURE = Path(__file__).parent / "fixtures" / "cart_context.json"
BOT = {"login": "reviewpilot[bot]", "type": "Bot", "id": 91}
USER = {"login": "maintainer", "type": "User", "id": 31}


class Source:
    def __init__(self, _github, _number, pull):
        self.head, self.merge_base = pull.head, pull.base
        self.fixture = CartFixture(FIXTURE)

    def tree(self, revision):
        return self.fixture.tree(
            self.fixture.head if revision == self.head else self.fixture.merge_base,
        )

    def changed_pages(self):
        return self.fixture.changed_pages()

    def read_blob(self, sha):
        return self.fixture.read_blob(sha)


class FakeGitHub:
    prefix = "/repos/sandbox/demo"

    def __init__(self):
        self.current = Pull(HEAD, BASE, "open", False)
        self.authorized = True
        self.reviews = []
        self.comments = []
        self.summaries = []
        self.writes = []
        self.fail_after = None
        self.fail_anchor = False

    def repo(self, _repository):
        return self

    def pull(self, _number):
        return self.current

    def check_installation(self):
        pass

    def maintainer(self, login, user_id):
        return self.authorized and (login, user_id) == (USER["login"], USER["id"])

    def owns(self, item):
        return item["user"] == BOT

    def pages(self, path):
        if path == "/pulls/7/reviews":
            yield self.reviews
        elif path == "/issues/7/comments":
            yield self.summaries
        elif path == "/pulls/7/comments":
            yield self.comments
        elif path.startswith("/pulls/7/reviews/"):
            review_id = int(path.split("/")[-2])
            yield [
                dict(item, line=None, original_line=None)
                for item in self.comments
                if item.get("pull_request_review_id") == review_id
            ]
        else:
            raise AssertionError(path)

    def api(self, method, path, payload=None):
        if method == "GET":
            group, item_id = path.split("/")[1], int(path.split("/")[-1])
            items = self.summaries if group == "issues" else self.comments
            found = next((item for item in items if item["id"] == item_id), None)
            if not found:
                raise GitHubError(404)
            return found
        self.writes.append((method, path, payload))
        if method == "POST" and path == "/pulls/7/reviews":
            if self.fail_anchor:
                raise GitHubError(422, anchor_error=True)
            item = {"user": BOT, "id": len(self.reviews) + 10, "body": payload["body"]}
            self.reviews.append(item)
            for comment in payload["comments"]:
                self.comments.append(
                    {
                        **comment,
                        "user": BOT,
                        "id": len(self.comments) + 100,
                        "pull_request_review_id": item["id"],
                        "original_line": comment["line"],
                        "original_commit_id": payload["commit_id"],
                        "pull_request_url": f"https://api.github.com{self.prefix}/pulls/7",
                    }
                )
        elif method == "POST" and path == "/issues/7/comments":
            item = {
                **payload,
                "user": BOT,
                "id": len(self.summaries) + 1000,
                "issue_url": f"https://api.github.com{self.prefix}/issues/7",
            }
            self.summaries.append(item)
        elif method == "PATCH" and path.startswith("/issues/comments/"):
            item = self.api("GET", path)
            item["body"] = payload["body"]
        elif method == "POST" and path.endswith("/replies"):
            item = {
                **payload,
                "user": BOT,
                "id": len(self.comments) + 100,
                "in_reply_to_id": int(path.split("/")[-2]),
            }
            self.comments.append(item)
        else:
            raise AssertionError((method, path))
        if self.fail_after == path:
            self.fail_after = None
            raise GitHubError(0)
        return item

    def add_command(self, root, body, *, ident=501):
        comment = {
            "id": ident,
            "user": USER,
            "body": body,
            "in_reply_to_id": root,
            "pull_request_url": f"https://api.github.com{self.prefix}/pulls/7",
        }
        self.comments.append(comment)
        return comment


def analyzer(context, _repo):
    return run_review(context, fake_fixture_provider(), counter=FAKE_COUNTER)


@pytest.fixture
def setup_worker(db, monkeypatch):
    monkeypatch.setenv("REVIEWPILOT_BOT_SLUG", "reviewpilot")
    queue, github = Queue(db), FakeGitHub()
    return queue, github, Worker(queue, github, analyzer, source=Source)


def run(worker):
    return worker.run_once(REPO_ID, INSTALLATION_ID, 7)


def records(db, table):
    with db.connect() as conn:
        return conn.execute(sa.select(table)).mappings().all()


def test_comment_review_suggestion_sticky_update_and_revision_dedup(db, setup_worker):
    queue, github, worker = setup_worker
    queue.enqueue(SCOPE, 7)
    assert run(worker) == "done"
    review = github.writes[0][2]
    assert review["event"] == "COMMENT" and review["commit_id"] == HEAD
    (inline,) = review["comments"]
    assert (inline["path"], inline["line"], inline["side"]) == ("src/shop/cart.py", 3, "RIGHT")
    assert "```suggestion\n        return 0\n```" in inline["body"]
    assert records(db, threads)[0]["root_id"] == 100
    assert len(github.summaries) == 1
    sticky = github.summaries[0]["id"]
    queue.enqueue(SCOPE, 7)
    assert run(worker) == "done"
    assert len(github.writes) == 2
    github.current = replace(github.current, head="c" * 40)
    queue.enqueue(SCOPE, 7)
    assert run(worker) == "done"
    assert len(github.reviews) == len(github.summaries) == 1
    assert github.writes[-1][:2] == ("PATCH", f"/issues/comments/{sticky}")
    assert "c" * 12 in github.summaries[0]["body"]


def test_signed_python_review_publishes_exact_proof_once(client, setup_worker):
    queue, github, _ = setup_worker

    def source(_github, _number, pull):
        head = AMOUNT_BASE.replace("3", "None")
        result = FixtureSource(
            {PATH: AMOUNT_BASE, "checkout.py": CALLER},
            {PATH: head, "checkout.py": CALLER},
            [[FileChange(PATH, PATH, local_patch(AMOUNT_BASE, head), 1, 1)]],
        )
        result.trees[pull.head] = result.trees[result.head]
        result.trees[pull.base] = result.trees[result.merge_base]
        result.head, result.merge_base = pull.head, pull.base
        return result

    def review(context, _repository):
        return run_review(
            context,
            FakeProvider(ModelResponse('{"lead":"impact"}', Usage(10, 3))),
            mode="python_ai",
        )

    worker = Worker(queue, github, review, source=source)
    assert send(client, pr(), "scoped-python").status_code == 202
    assert send(client, pr(), "scoped-python").status_code == 202
    assert run(worker) == "done"
    assert run(worker) is None
    (inline,) = github.comments
    assert (inline["path"], inline["line"], inline["side"]) == ("amount.py", 2, "RIGHT")
    assert "Base returned 4" in inline["body"]
    assert "Suggested fix" in inline["body"]
    assert "checkout.py L4" in inline["body"]
    assert len(github.summaries) == 1


def test_signed_diagnostic_review_publishes_advice_without_an_executable_fix(client, setup_worker):
    queue, github, _ = setup_worker
    path, base, head = "total.py", "total = 1\nprint(total)\n", "total = 1\nprint(totla)\n"

    class DiagnosticSource(FixtureSource):
        merge_base, head = BASE, HEAD

    def source(_github, _number, _pull):
        return DiagnosticSource(
            {path: base}, {path: head}, [[FileChange(path, path, local_patch(base, head), 1, 1)]]
        )

    def review(context, _repository):
        response = ModelResponse(
            '{"notes":[{"id":1,"explanation":"totla is undefined.",'
            '"suggested_fix":"Change totla to the defined name total."}]}',
            Usage(15, 5),
        )
        return run_review(context, FakeProvider(response), mode="diagnostics_ai")

    worker = Worker(queue, github, review, source=source)
    assert send(client, pr(), "diagnostic").status_code == 202
    assert send(client, pr(), "diagnostic").status_code == 202
    assert run(worker) == "done" and run(worker) is None
    (item,) = github.comments
    assert item["path"] == path and item["line"] == 2
    assert "F821" in item["body"] and "Change totla" in item["body"]
    assert chr(96) * 3 + "suggestion" not in item["body"]


@pytest.mark.parametrize("endpoint", ["/pulls/7/reviews", "/issues/7/comments"])
def test_lost_write_response_is_reconciled_after_worker_restart(db, setup_worker, endpoint):
    queue, github, worker = setup_worker
    queue.enqueue(SCOPE, 7)
    github.fail_after = endpoint
    assert run(worker) == "retry"
    assert any(item["state"] == "sending" for item in records(db, publications))
    with db.begin() as conn:
        conn.execute(jobs.update().values(run_after=sa.func.now() - timedelta(seconds=1)))
    assert run(Worker(Queue(db), github, analyzer, source=Source)) == "done"
    assert Counter(path for method, path, _ in github.writes if method == "POST") == {
        "/pulls/7/reviews": 1,
        "/issues/7/comments": 1,
    }
    assert len(records(db, threads)) == 1


def test_anchor_422_moves_advice_to_summary_without_loop(db, setup_worker):
    queue, github, worker = setup_worker
    github.fail_anchor = True
    queue.enqueue(SCOPE, 7)
    assert run(worker) == "done"
    assert len(github.writes) == 2 and not github.reviews
    assert "Empty carts break checkout" in github.summaries[0]["body"]
    assert {item["state"] for item in records(db, publications)} == {"done", "fallback"}


def test_changed_head_between_analysis_and_publication_is_superseded(db, setup_worker):
    queue, github, _ = setup_worker
    queue.enqueue(SCOPE, 7)

    def change(context, repository):
        github.current = replace(github.current, head="c" * 40)
        return analyzer(context, repository)

    assert run(Worker(queue, github, change, source=Source)) == "stale"
    assert not github.writes
    assert {item["state"] for item in records(db, jobs)} == {"queued", "stale"}
    assert run(Worker(queue, github, analyzer, source=Source)) == "done"
    assert github.writes[0][2]["commit_id"] == "c" * 40


@pytest.mark.parametrize(
    ("kind", "body", "authorized", "valid"),
    [
        ("review_pr", None, True, False),
        ("review", "@reviewpilot review", True, False),
        ("review", f"@reviewpilot review {HEAD} {BASE}", False, False),
        ("review", f"@reviewpilot review {'c' * 40} {BASE}", True, False),
        ("review", f"@reviewpilot review {HEAD} {'c' * 40}", True, False),
        ("review", f"@reviewpilot review {HEAD} {BASE}", True, True),
    ],
)
def test_hosted_review_requires_maintainer_approval_for_exact_revisions(
    client, setup_worker, kind, body, authorized, valid
):
    queue, github, _ = setup_worker
    calls = []

    def instrumented(context, repository):
        calls.append(context.head)
        return analyzer(context, repository)

    worker = Worker(queue, github, instrumented, source=Source, require_review_approval=True)
    github.authorized = authorized
    if kind == "review_pr":
        assert send(client, pr(), "auto-review").status_code == 202
    else:
        comment = {
            "id": 501,
            "user": USER,
            "body": body,
            "issue_url": f"https://api.github.com{github.prefix}/issues/7",
        }
        github.summaries.append(comment)
        payload = {
            "action": "created",
            "installation": {"id": INSTALLATION_ID},
            "repository": {"id": REPO_ID, "private": False},
            "issue": {"number": 7, "pull_request": {"url": "https://api.github.com/example"}},
            "comment": comment,
            "sender": USER,
        }
        assert send(client, payload, "approval", "issue_comment").status_code == 202
    assert run(worker) == ("done" if valid else "stale")
    assert calls == ([HEAD] if valid else [])
    assert bool(github.writes) is valid


def test_exact_signed_reply_routes_once_and_checks_current_permissions(client, setup_worker):
    queue, github, worker = setup_worker
    queue.enqueue(SCOPE, 7)
    assert run(worker) == "done"
    comment = github.add_command(100, "@reviewpilot explain")
    payload = {
        "action": "created",
        "installation": {"id": INSTALLATION_ID},
        "repository": {"id": REPO_ID, "private": False},
        "pull_request": {"number": 7},
        "comment": comment,
        "sender": USER,
    }
    assert send(client, payload, "reply-1", "pull_request_review_comment").status_code == 202
    assert send(client, payload, "reply-2", "pull_request_review_comment").status_code == 202
    assert run(worker) == "done"
    assert run(worker) is None
    assert github.writes[-1][1] == "/pulls/7/comments/100/replies"
    assert "TypeError" in github.writes[-1][2]["body"]
    github.authorized = False
    newer = github.add_command(100, "@reviewpilot fix", ident=502)
    queue.enqueue(SCOPE, 7, comment=newer, command="fix", root=100)
    assert run(worker) == "stale"
    assert len(github.writes) == 3


def test_bot_webhook_is_acknowledged_without_creating_work(client, setup_worker):
    _, _, worker = setup_worker
    payload = {
        "action": "created",
        "installation": {"id": INSTALLATION_ID},
        "repository": {"id": REPO_ID, "private": False},
        "pull_request": {"number": 7},
        "sender": BOT,
        "comment": {"id": 501, "user": BOT, "body": "@reviewpilot fix", "in_reply_to_id": 100},
    }
    assert send(client, payload, "bot-1", "pull_request_review_comment").status_code == 202
    assert run(worker) is None


def test_thread_resolution_survives_a_late_unresolved_delivery(db, client, setup_worker):
    queue, github, worker = setup_worker
    queue.enqueue(SCOPE, 7)
    assert run(worker) == "done"
    payload = {
        "action": "resolved",
        "installation": {"id": INSTALLATION_ID},
        "repository": {"id": REPO_ID, "private": False},
        "pull_request": {"number": 7},
        "thread": {"comments": [{"id": 100}]},
        "updated_at": "2026-12-24T00:00:10Z",
    }
    assert send(client, payload, "resolved-1", "pull_request_review_thread").status_code == 202
    payload.update(action="unresolved", updated_at="2026-12-24T00:00:08Z")
    assert send(client, payload, "resolved-2", "pull_request_review_thread").status_code == 202
    assert records(db, threads)[0]["resolved"]
    comment = github.add_command(100, "@reviewpilot explain")
    queue.enqueue(SCOPE, 7, comment=comment, command="explain", root=100)
    assert run(worker) == "done"
    assert len(github.writes) == 2


def test_fix_reloads_anchor_and_old_revision_gets_stale_reply(setup_worker):
    queue, github, worker = setup_worker
    queue.enqueue(SCOPE, 7)
    assert run(worker) == "done"
    fresh = github.add_command(100, "@reviewpilot fix")
    queue.enqueue(SCOPE, 7, comment=fresh, command="fix", root=100)
    assert run(worker) == "done"
    assert "```suggestion" in github.writes[-1][2]["body"]
    github.current = replace(github.current, head="c" * 40)
    later = github.add_command(100, "@reviewpilot fix", ident=502)
    queue.enqueue(SCOPE, 7, comment=later, command="fix", root=100)
    assert run(worker) == "done"
    reply = github.writes[-1][2]["body"]
    assert "a" * 12 in reply and "c" * 12 in reply and "```suggestion" not in reply


def test_expired_lease_can_be_reclaimed_and_old_generation_cannot_finalize(db, setup_worker):
    queue, _, _ = setup_worker
    queue.enqueue(SCOPE, 7)
    job = queue.claim(REPO_ID, INSTALLATION_ID)
    assert job and queue.claim(REPO_ID, INSTALLATION_ID) is None
    with db.begin() as conn:
        past = sa.func.now() - timedelta(seconds=1)
        conn.execute(jobs.update().values(lease_until=past))
        conn.execute(pr_leases.update().values(expires_at=past))
    recovered = queue.claim(REPO_ID, INSTALLATION_ID)
    assert recovered.id == job.id and recovered.generation > job.generation
    with pytest.raises(LeaseLost):
        queue.finish(job, "done")
    queue.finish(recovered, "done")


def test_multiline_guard_rejects_stale_text_and_invalid_replacement():
    patch = parse_patch("@@ -0,0 +1,3 @@\n+def f():\n+    a = 1\n+    return a")
    current = patch, ("def f():", "    a = 1", "    return a"), True
    entry = {
        "start": 2,
        "line": 3,
        "expected": ["    a = 1", "    return a"],
        "replacement": ["    return 1"],
    }
    assert suggestion(entry, current) == "```suggestion\n    return 1\n```"
    assert suggestion(dict(entry, expected=["different"]), current) is None
    assert suggestion(dict(entry, replacement=["    return ("]), current) is None


def test_jwt_and_token_exchange_are_scoped_cached_and_use_short_rs256():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    now = datetime.now(UTC)
    requests = []

    def transport(method, path, token, payload):
        claims = jwt.decode(token, key.public_key(), algorithms=["RS256"], issuer="42")
        assert claims["exp"] - claims["iat"] < 600
        requests.append((method, path, payload))
        return {"token": "fixture-token", "expires_at": (now + timedelta(hours=1)).isoformat()}

    app = GitHubApp(42, pem, transport=transport, clock=lambda: now.timestamp())
    assert app.token(SCOPE) == app.token(SCOPE) == "fixture-token"
    assert requests == [
        (
            "POST",
            f"/app/installations/{INSTALLATION_ID}/access_tokens",
            {
                "repository_ids": [REPO_ID],
                "permissions": {"contents": "read", "pull_requests": "write"},
            },
        )
    ]
