import base64
import http.client
import json
import re
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from threading import Lock
from urllib.parse import quote

import jwt

from reviewpilot.context.source import Blob, FileChange, SourceError

SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
COMPONENT = re.compile(r"[A-Za-z0-9_.-]{1,100}")
MAX_RESPONSE = 24 * 1024 * 1024


class GitHubError(Exception):
    def __init__(self, status: int, headers: dict | None = None, *, anchor_error: bool = False):
        super().__init__(f"github_{status}" if status else "github_transport")
        self.status = status
        self.headers = headers or {}
        self.anchor_error = anchor_error

    @property
    def throttled(self):
        return self.status == 429 or (
            self.status == 403
            and ("retry-after" in self.headers or self.headers.get("x-ratelimit-remaining") == "0")
        )


def request(method, path, token, payload=None):
    try:
        with closing(http.client.HTTPSConnection("api.github.com", timeout=15)) as conn:
            conn.request(
                method,
                path,
                body=json.dumps(payload) if payload is not None else None,
                headers={
                    **({"Authorization": f"Bearer {token}"} if token else {}),
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2026-03-10",
                    "User-Agent": "ReviewPilot",
                    "Content-Type": "application/json",
                },
            )
            response = conn.getresponse()
            headers = {name.lower(): value for name, value in response.getheaders()}
            status = response.status
            body = response.read(MAX_RESPONSE + 1)
    except (OSError, http.client.HTTPException):
        raise GitHubError(0) from None
    try:
        if len(body) > MAX_RESPONSE:
            raise ValueError
        data = json.loads(body) if body else None
    except (ValueError, RecursionError):
        raise GitHubError(status if status >= 400 else 0, headers) from None
    if not 200 <= status < 300:
        # Persist only the classification, never a response body or credential.
        errors = json.dumps(data).lower() if status == 422 else ""
        anchor = status == 422 and any(
            word in errors for word in ('"line"', '"path"', "position", "diff hunk", '"start_line"')
        )
        raise GitHubError(status, headers, anchor_error=anchor)
    return data


@dataclass(frozen=True)
class Repository:
    repo_id: int
    installation_id: int
    owner: str
    name: str
    hosted_ai_allowed: bool = False


@dataclass(frozen=True)
class Pull:
    head: str
    base: str
    state: str
    draft: bool


class GitHubApp:
    def __init__(self, app_id: int, private_key: bytes, *, transport=request, clock=time.time):
        if app_id <= 0:
            raise ValueError("Invalid App ID")
        self.app_id = app_id
        self._key = private_key
        self._request = transport
        self._clock = clock
        self._tokens = {}
        self._lock = Lock()
        self._bot_login: str | None = None

    def _jwt(self):
        now = int(self._clock())
        return jwt.encode(
            {"iat": now - 60, "exp": now + 480, "iss": str(self.app_id)},
            self._key,
            algorithm="RS256",
        )

    def app_request(self, method, path, payload=None):
        return self._request(method, path, self._jwt(), payload)

    @property
    def bot_login(self):
        if self._bot_login is None:
            data = self.app_request("GET", "/app")
            if data["id"] != self.app_id or not COMPONENT.fullmatch(data["slug"]):
                raise GitHubError(403)
            self._bot_login = data["slug"] + "[bot]"
        return self._bot_login

    def token(self, repository: Repository):
        key = (repository.installation_id, repository.repo_id)
        with self._lock:
            token, expiry = self._tokens.get(key, ("", 0))
            if expiry <= self._clock() + 60:
                data = self.app_request(
                    "POST",
                    f"/app/installations/{key[0]}/access_tokens",
                    {
                        "repository_ids": [key[1]],
                        "permissions": {"contents": "read", "pull_requests": "write"},
                    },
                )
                token = data["token"]
                expiry = datetime.fromisoformat(data["expires_at"]).timestamp()
                if not token or expiry <= self._clock():
                    raise GitHubError(403)
                self._tokens[key] = token, expiry
            return token

    def repo(self, repository: Repository):
        return GitHubRepository(self, repository)


class GitHubRepository:
    def __init__(self, app: GitHubApp, repository: Repository):
        if any(
            not COMPONENT.fullmatch(value) or value in {".", ".."}
            for value in (repository.owner, repository.name)
        ):
            raise ValueError("Invalid repository name")
        self.app, self.repository = app, repository
        self.prefix = f"/repos/{repository.owner}/{repository.name}"

    def api(self, method, path, payload=None):
        return self.app._request(
            method, self.prefix + path, self.app.token(self.repository), payload
        )

    def pages(self, path):
        sep = "&" if "?" in path else "?"
        for page in range(1, 32):
            items = self.api("GET", f"{path}{sep}per_page=100&page={page}")
            if not isinstance(items, list):
                raise GitHubError(0)
            yield items
            if len(items) < 100:
                return
        raise GitHubError(0)

    def check_installation(self):
        data = self.app.app_request("GET", self.prefix + "/installation")
        if data["id"] != self.repository.installation_id or data.get("suspended_at"):
            raise GitHubError(403)

    def pull(self, number: int) -> Pull:
        item = self.api("GET", f"/pulls/{number}")
        base, head = item["base"], item["head"]
        # Both endpoints must belong to this explicitly approved public repository.
        for ref in (base, head):
            repo = ref.get("repo") or {}
            if repo.get("id") != self.repository.repo_id or repo.get("private") is not False:
                raise GitHubError(403)
            if not SHA.fullmatch(ref["sha"]):
                raise GitHubError(0)
        return Pull(head["sha"], base["sha"], item["state"], item["draft"])

    def owns(self, comment):
        actor = comment.get("user") or {}
        app = comment.get("performed_via_github_app") or {}
        return (
            actor.get("type") == "Bot"
            and actor.get("login") == self.app.bot_login
            and app.get("id", self.app.app_id) == self.app.app_id
        )

    def maintainer(self, login: str, user_id: int) -> bool:
        try:
            data = self.api("GET", f"/collaborators/{quote(login, safe='')}/permission")
        except GitHubError as error:
            if error.status == 404:
                return False
            raise
        return data["user"]["id"] == user_id and data.get("role_name") in {"admin", "maintain"}


class PullSource:
    def __init__(self, github: GitHubRepository, number: int, pull: Pull):
        self.github, self.number, self.head = github, number, pull.head
        compare = github.api("GET", f"/compare/{pull.base}...{pull.head}?per_page=1")
        self.merge_base = compare["merge_base_commit"]["sha"]
        if not SHA.fullmatch(self.merge_base):
            raise GitHubError(0)
        self._trees = {}
        self._changes = None

    def changed_pages(self):
        if self._changes is None:
            self._changes = [
                tuple(
                    FileChange(
                        None
                        if item["status"] == "added"
                        else item.get("previous_filename", item["filename"]),
                        None if item["status"] == "removed" else item["filename"],
                        item.get("patch"),
                        item["additions"],
                        item["deletions"],
                    )
                    for item in page
                )
                for page in self.github.pages(f"/pulls/{self.number}/files")
            ]
        return iter(self._changes)

    def tree(self, revision):
        if revision not in self._trees:
            commit = self.github.api("GET", f"/git/commits/{revision}")
            sha = commit["tree"]["sha"]
            if not SHA.fullmatch(sha):
                raise GitHubError(0)
            data = self.github.api("GET", f"/git/trees/{sha}?recursive=1")
            if data.get("truncated"):
                raise SourceError("truncated_tree")
            self._trees[revision] = {
                item["path"]: Blob(
                    item["sha"], item.get("size", 0), item["mode"] in {"100644", "100755"}
                )
                for item in data["tree"]
                if item["type"] != "tree" and SHA.fullmatch(item["sha"])
            }
        return self._trees[revision]

    def read_blob(self, sha):
        if not SHA.fullmatch(sha):
            raise SourceError("invalid_blob")
        data = self.github.api("GET", f"/git/blobs/{sha}")
        if data.get("encoding") != "base64" or data.get("sha") != sha:
            raise SourceError("invalid_blob")
        try:
            return base64.b64decode("".join(data["content"].split()), validate=True)
        except ValueError:
            raise SourceError("invalid_blob") from None
