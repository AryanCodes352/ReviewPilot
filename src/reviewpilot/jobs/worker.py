import random
import threading
import time

from reviewpilot.context.pipeline import build_context
from reviewpilot.context.source import SourceError
from reviewpilot.events import approved_revision_pair, command_from_body
from reviewpilot.github.client import GitHubError, PullSource
from reviewpilot.github.render import (
    location,
    make_findings,
    marked,
    marker,
    plan_key,
    suggestion,
    summary,
)
from reviewpilot.jobs.queue import MAX_ATTEMPTS, LeaseLost


class Stale(Exception):
    def __init__(self, refresh: bool):
        self.refresh = refresh


class PendingRemote(Exception):
    pass


class ReplyRevisionChanged(Exception):
    pass


class ReviewDeferred(Exception):
    def __init__(self, reason: str, delay: int):
        self.reason, self.delay = reason, delay


def retry_delay(error, attempts: int) -> float:
    delay = min(300, 2**attempts) + random.random()
    if isinstance(error, GitHubError):
        try:
            delay = max(delay, int(error.headers.get("retry-after", 0)))
            if error.headers.get("x-ratelimit-remaining") == "0":
                delay = max(delay, int(error.headers.get("x-ratelimit-reset", 0)) - time.time())
            elif error.throttled and "retry-after" not in error.headers:
                delay = max(delay, 60)
        except ValueError:
            pass
    return delay


class Worker:
    def __init__(self, queue, app, analyzer, *, source=PullSource, require_review_approval=False):
        self.queue, self.app, self.analyzer, self.source = queue, app, analyzer, source
        self.require_review_approval = require_review_approval

    def _check_incoming(self, github, job, pull) -> bool:
        if not job.source_comment_id or not job.command_login or not job.command_user_id:
            return False
        group = "issues" if job.kind == "review" else "pulls"
        try:
            item = github.api("GET", f"/{group}/comments/{job.source_comment_id}")
        except GitHubError as error:
            if error.status == 404:
                return False
            raise
        user = item.get("user") or {}
        prefix = f"https://api.github.com{github.prefix}"
        expected_url = f"{prefix}/{group}/{job.number}"
        target_url = item.get("issue_url" if group == "issues" else "pull_request_url", "")
        return (
            user.get("type") == "User"
            and user.get("id") == job.command_user_id
            and user.get("login") == job.command_login
            and target_url == expected_url
            and command_from_body(item.get("body") or "") == job.kind
            and (
                not self.require_review_approval
                or job.kind != "review"
                or approved_revision_pair(item.get("body") or "") == (pull.head, pull.base)
            )
            and (group == "issues" or item.get("in_reply_to_id") == job.root_comment_id)
            and github.maintainer(job.command_login, job.command_user_id)
        )

    def _guard(self, github, job, pull):
        github.check_installation()
        current = github.pull(job.number)
        allow_draft = job.kind == "review"
        if current.state != "open" or current.draft and not allow_draft:
            raise Stale(False)
        if (pull.head, pull.base) != (current.head, current.base):
            if job.kind in {"explain", "fix"}:
                raise ReplyRevisionChanged()
            raise Stale(job.kind in {"review", "review_pr"})
        if job.kind != "review_pr" and not self._check_incoming(github, job, current):
            raise Stale(False)
        self.queue.assert_current(job)

    def _root_is_owned(self, github, job, fingerprint):
        try:
            root = github.api("GET", f"/pulls/comments/{job.root_comment_id}")
        except GitHubError as error:
            if error.status == 404:
                return False
            raise
        return (
            github.owns(root)
            and not root.get("in_reply_to_id")
            and root.get("pull_request_url")
            == (f"https://api.github.com{github.prefix}/pulls/{job.number}")
            and marked(root, marker("finding", fingerprint))
        )

    def _plan(self, github, job, pull):
        scope = (job.repository.installation_id, job.repository.repo_id, job.number)
        common = {"head": pull.head, "base": pull.base}
        if job.kind in {"explain", "fix"}:
            root = self.queue.root(job)
            if (
                not root
                or root["resolved"]
                or self.queue.replies_at_limit(job)
                or not self._root_is_owned(github, job, root["fingerprint"])
            ):
                return []
            data = root["data"]
            old, new = root["head"][:12], pull.head[:12]
            if root["head"] != pull.head:
                body = f"This finding was anchored to `{old}`. The current revision is `{new}`."
            elif job.kind == "explain":
                body = data["details"]
            else:
                source = self.source(github, job.number, pull)
                current = location(source, data["path"])
                block = suggestion(data, current)
                body = block or f"Regression check: {data['test']}"
            key = plan_key(*scope, "reply", job.source_comment_id)
            return [
                dict(
                    common,
                    key=key,
                    kind="reply",
                    payload={
                        "body": body + "\n\n" + marker("reply", key),
                        "root_id": job.root_comment_id,
                        "fingerprint": root["fingerprint"],
                    },
                )
            ]

        source = self.source(github, job.number, pull)
        context = build_context(source)
        if self.require_review_approval:
            self._guard(github, job, pull)
        report = self.analyzer(context, job.repository)
        inline, rows = make_findings(context, report, source, self.queue.previous_threads(job))
        review_key = plan_key(*scope, "review", pull.head)
        summary_key = plan_key(*scope, "summary", pull.head, pull.base, job.source_comment_id or 0)
        plans = [
            dict(
                common,
                key=summary_key,
                kind="summary",
                payload={
                    "body": summary(report, rows, pull.head),
                    "marker": marker("summary", f"{scope[1]}:{scope[2]}"),
                },
            )
        ]
        if inline:
            plans.append(dict(common, key=review_key, kind="review", payload={"inline": inline}))
        return plans

    def _find(self, github, path, wanted):
        return next(
            (
                item
                for page in github.pages(path)
                for item in page
                if marked(item, wanted) and github.owns(item)
            ),
            None,
        )

    def _update(self, job, op, state, **values):
        self.queue.update_intent(job, op["key"], state, **values)

    def _post(self, github, job, pull, op, path, content, *, method="POST"):
        self._guard(github, job, pull)
        self._update(job, op, "sending")
        try:
            return github.api(method, path, content)
        except GitHubError as error:
            if error.throttled or (0 < error.status < 500):
                self._update(job, op, "planned")
            raise

    def _register_review(self, github, job, op, remote):
        comments = {
            line: item
            # The review-specific collection can omit line and side coordinates.
            for page in github.pages(f"/pulls/{job.number}/comments")
            for item in page
            if item.get("pull_request_review_id") == remote["id"]
            and github.owns(item)
            and not item.get("in_reply_to_id")
            for line in (item.get("body") or "").splitlines()
            if line.startswith("<!-- reviewpilot:finding:")
        }
        roots = []
        for data in op["payload"]["inline"]:
            item = comments.get(marker("finding", data["fingerprint"]))
            if not item:
                raise PendingRemote()
            if (
                item.get("path") != data["path"]
                or item.get("original_line", item.get("line")) != data["line"]
                or item.get("original_commit_id", op["head"]) != op["head"]
            ):
                raise PendingRemote()
            roots.append({"id": item["id"], "head": op["head"], "data": data})
        self._update(job, op, "done", roots=roots, remote_id=remote["id"])

    def _inline_content(self, github, job, pull, records, *, remap=False):
        source = self.source(github, job.number, pull)
        payload = []
        mapped = []
        cache = {}
        for record in records:
            data = dict(record)
            path = data["path"]
            if path not in cache:
                cache[path] = location(source, path)
            current = cache[path]
            if not current:
                continue
            patch, lines, _ = current
            first, last = data["start"], data["line"]
            expected = tuple(data["expected"])
            if not patch.anchor("RIGHT", last, first) or lines[first - 1 : last] != expected:
                if not remap:
                    continue
                width = len(expected)
                matches = [
                    row.new
                    for hunk in patch.hunks
                    for row in hunk.lines
                    if row.kind == "added"
                    and patch.anchor("RIGHT", row.new, row.new - width + 1)
                    and lines[row.new - width : row.new] == expected
                ]
                if len(matches) != 1:
                    continue
                first, last = matches[0] - width + 1, matches[0]
                data.update(start=first, line=last)
            body = f"**{data['title']}**\n\n{data['details']}\n\nRegression check: {data['test']}"
            block = suggestion(data, current)
            if block:
                body += "\n\n" + block
            body += "\n\n" + marker("finding", data["fingerprint"])
            item = {"path": path, "line": last, "side": "RIGHT", "body": body}
            if first != last:
                item.update(start_line=first, start_side="RIGHT")
            mapped.append(data)
            payload.append(item)
        return mapped, payload

    def _review(self, github, job, pull, op):
        path = f"/pulls/{job.number}/reviews"
        wanted = marker("review", op["key"])
        existing = self._find(github, path, wanted)
        if existing:
            self._register_review(github, job, op, existing)
            return
        if op["state"] == "sending":
            raise PendingRemote()

        records = op["payload"]["inline"]
        mapped, comments = self._inline_content(github, job, pull, records)
        if not comments:
            self._update(job, op, "fallback")
            return
        payload = dict(op["payload"], inline=mapped)
        self._update(job, op, "planned", payload=payload)
        op = dict(op, payload=payload)
        try:
            remote = self._post(
                github,
                job,
                pull,
                op,
                path,
                {
                    "commit_id": pull.head,
                    "event": "COMMENT",
                    "body": wanted,
                    "comments": comments,
                },
            )
        except GitHubError as error:
            if error.status != 422 or not error.anchor_error:
                raise
            if payload.get("remapped"):
                self._update(job, op, "fallback")
                return
            self._guard(github, job, pull)
            existing = self._find(github, path, wanted)
            if existing:
                self._register_review(github, job, op, existing)
                return
            mapped, remapped = self._inline_content(github, job, pull, records, remap=True)
            if not remapped or remapped == comments:
                self._update(job, op, "fallback")
                return
            payload = {"inline": mapped, "remapped": True}
            self._update(job, op, "planned", payload=payload)
            op = dict(op, payload=payload)
            try:
                remote = self._post(
                    github,
                    job,
                    pull,
                    op,
                    path,
                    {
                        "commit_id": pull.head,
                        "event": "COMMENT",
                        "body": wanted,
                        "comments": remapped,
                    },
                )
            except GitHubError as retry:
                if retry.status != 422 or not retry.anchor_error:
                    raise
                self._update(job, op, "fallback")
                return
        self._register_review(github, job, op, remote)

    def _summary(self, github, job, pull, op):
        path = f"/issues/{job.number}/comments"
        wanted = op["payload"]["marker"]
        body = op["payload"]["body"] + "\n\n" + wanted
        existing = None
        if known := self.queue.summary_id(job):
            try:
                current = github.api("GET", f"/issues/comments/{known}")
                if marked(current, wanted) and github.owns(current):
                    existing = current
            except GitHubError as error:
                if error.status != 404:
                    raise
        existing = existing or self._find(github, path, wanted)
        if existing:
            if existing["body"] != body:
                self._post(
                    github,
                    job,
                    pull,
                    op,
                    f"/issues/comments/{existing['id']}",
                    {"body": body},
                    method="PATCH",
                )
            remote = existing
        elif op["state"] == "sending" or self.queue.another_summary_pending(job, op["key"]):
            raise PendingRemote()
        else:
            remote = self._post(github, job, pull, op, path, {"body": body})
        self._update(job, op, "done", remote_id=remote["id"])

    def _reply(self, github, job, pull, op):
        payload = op["payload"]
        if not self._root_is_owned(github, job, payload["fingerprint"]):
            raise Stale(False)
        existing = self._find(github, f"/pulls/{job.number}/comments", marker("reply", op["key"]))
        if existing:
            remote = existing
        elif op["state"] == "sending":
            raise PendingRemote()
        else:
            remote = self._post(
                github,
                job,
                pull,
                op,
                f"/pulls/{job.number}/comments/{payload['root_id']}/replies",
                {"body": payload["body"]},
            )
        self._update(job, op, "done", remote_id=remote["id"])

    def _process(self, job):
        if self.require_review_approval and job.kind == "review_pr":
            # Open and synchronize events cannot authorize model calls or publication.
            raise Stale(False)
        github = self.app.repo(job.repository)
        github.check_installation()
        pull = github.pull(job.number)
        if pull.state != "open" or pull.draft and job.kind != "review":
            raise Stale(False)
        if job.kind != "review_pr" and not self._check_incoming(github, job, pull):
            raise Stale(False)
        pending = self.queue.intents(job)
        if not pending:
            self.queue.stage(job, self._plan(github, job, pull))
            pending = self.queue.intents(job)
        for op in pending:
            if op["state"] in {"done", "fallback"}:
                continue
            if (op["head"], op["base"]) != (pull.head, pull.base):
                if op["kind"] == "reply":
                    if op["state"] == "sending":
                        existing = self._find(
                            github, f"/pulls/{job.number}/comments", marker("reply", op["key"])
                        )
                        if not existing:
                            raise PendingRemote()
                        self._update(job, op, "done", remote_id=existing["id"])
                        continue
                    plans = self._plan(github, job, pull)
                    if not plans:
                        raise Stale(False)
                    replacement = plans[0]
                    self._update(
                        job,
                        op,
                        "planned",
                        head=pull.head,
                        base=pull.base,
                        payload=replacement["payload"],
                    )
                    self._reply(github, job, pull, dict(op, **replacement))
                    continue
                # Reconcile previously attempted writes before abandoning a stale operation.
                if op["state"] == "sending" and op["kind"] == "review":
                    existing = self._find(
                        github, f"/pulls/{job.number}/reviews", marker("review", op["key"])
                    )
                    if existing:
                        self._register_review(github, job, op, existing)
                raise Stale(job.kind in {"review_pr", "review"})
            {"review": self._review, "summary": self._summary, "reply": self._reply}[op["kind"]](
                github,
                job,
                pull,
                op,
            )

    def run_once(self, repo_id, installation_id, number=None):
        job = self.queue.claim(repo_id, installation_id, number)
        if not job:
            return None
        stopped = threading.Event()
        lost = threading.Event()

        def heartbeat():
            while not stopped.wait(30):
                try:
                    self.queue.refresh(job)
                except Exception:
                    lost.set()
                    return

        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        state, code, delay, refresh, defer = "done", None, 0, False, False
        try:
            self._process(job)
        except Stale as error:
            state, refresh = "stale", error.refresh
        except ReplyRevisionChanged:
            state = "retry" if job.attempts < MAX_ATTEMPTS else "dead"
            code = "reply_revision_changed"
        except ReviewDeferred as error:
            state, code, delay, defer = "retry", error.reason, error.delay, True
        except (GitHubError, PendingRemote) as error:
            retryable = not isinstance(error, GitHubError) or (
                error.throttled or error.status == 0 or error.status >= 500
            )
            state = "retry" if retryable and job.attempts < MAX_ATTEMPTS else "dead"
            code = str(error) if isinstance(error, GitHubError) else "reconciliation_pending"
            delay = retry_delay(error, job.attempts)
        except (SourceError, ValueError, KeyError):
            state, code = "dead", "invalid_source_or_response"
        except LeaseLost:
            lost.set()
        finally:
            stopped.set()
            thread.join()
        if lost.is_set():
            return "lease_lost"
        try:
            self.queue.finish(job, state, code, delay, refresh_pr=refresh, defer=defer)
        except LeaseLost:
            return "lease_lost"
        return state
