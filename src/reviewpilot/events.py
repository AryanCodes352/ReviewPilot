import os
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

GitHubID = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
PRNumber = Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]
Action = Annotated[str, StringConstraints(min_length=1, max_length=64)]
PR_ACTIONS = {
    "opened",
    "synchronize",
    "reopened",
    "ready_for_review",
    "closed",
    "converted_to_draft",
}


class Entity(BaseModel):
    id: GitHubID


class Envelope(BaseModel):
    action: Action | None = None
    installation: Entity | None = None
    repository: Entity | None = None


class Repository(Entity):
    private: Annotated[bool, Field(strict=True)]


class PullRequest(BaseModel):
    number: PRNumber
    draft: Annotated[bool, Field(strict=True)]
    updated_at: AwareDatetime


class PullRequestEvent(Envelope):
    action: Action
    installation: Entity
    repository: Repository
    number: PRNumber
    pull_request: PullRequest


class UninstallEvent(Envelope):
    installation: Entity


class RepositoriesRemovedEvent(UninstallEvent):
    repositories_removed: list[Entity]


@dataclass(frozen=True)
class Delivery:
    delivery_id: str
    event: str
    action: str | None
    installation_id: int | None
    repo_id: int | None
    pr_number: int | None = None
    private: bool = False
    draft: bool = False
    updated_at: datetime | None = None
    removes_access: bool = False
    removed_repo_ids: tuple[int, ...] = ()
    command: str | None = None
    comment_id: int | None = None
    root_comment_id: int | None = None
    command_user_id: int | None = None
    command_login: str | None = None


class Actor(Entity):
    login: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,95}(?:\[bot\])?$")]
    type: str


class Comment(Entity):
    user: Actor
    body: str
    in_reply_to_id: GitHubID | None = None


class CommentTarget(BaseModel):
    number: PRNumber
    pull_request: dict | None = None


class CommentEvent(Envelope):
    installation: Entity | None = None
    repository: Repository | None = None
    sender: Actor
    comment: Comment
    issue: CommentTarget | None = None
    pull_request: CommentTarget | None = None


class ThreadComment(Entity):
    in_reply_to_id: GitHubID | None = None


class ThreadEvent(Envelope):
    repository: Repository
    pull_request: CommentTarget
    thread: dict
    updated_at: AwareDatetime | None = None


def command_from_body(body: str) -> str | None:
    if approved_revision_pair(body):
        return "review"
    slug = os.environ.get("REVIEWPILOT_BOT_SLUG", "reviewpilot")
    match = re.fullmatch(rf"@{re.escape(slug)} (review|explain|fix)", body.strip(), re.IGNORECASE)
    return match[1].lower() if match else None


def approved_revision_pair(body: str) -> tuple[str, str] | None:
    slug = os.environ.get("REVIEWPILOT_BOT_SLUG", "reviewpilot")
    match = re.fullmatch(
        rf"@{re.escape(slug)} review ([0-9a-f]{{40}}) ([0-9a-f]{{40}})",
        body.strip(),
        re.IGNORECASE,
    )
    return (match[1].lower(), match[2].lower()) if match else None


def parse_delivery(delivery_id: str, event: str, body: bytes) -> Delivery:
    envelope = Envelope.model_validate_json(body)
    action = envelope.action
    fields = {
        "delivery_id": delivery_id,
        "event": event,
        "action": action,
        "installation_id": envelope.installation.id if envelope.installation else None,
        "repo_id": envelope.repository.id if envelope.repository else None,
    }
    if event == "pull_request" and action in PR_ACTIONS:
        payload = PullRequestEvent.model_validate_json(body)
        if payload.number != payload.pull_request.number:
            raise ValueError("Pull request numbers differ")
        return Delivery(
            **fields,
            pr_number=payload.number,
            private=payload.repository.private,
            draft=payload.pull_request.draft,
            updated_at=payload.pull_request.updated_at,
        )
    if event in {"issue_comment", "pull_request_review_comment"} and action == "created":
        # Webhook deliveries without an installation/repository are outside App intake.
        if not envelope.installation or not envelope.repository:
            return Delivery(**fields)
        comment = CommentEvent.model_validate_json(body)
        intent = command_from_body(comment.comment.body)
        if comment.sender.type != "User" or comment.sender != comment.comment.user:
            return Delivery(**fields)
        issue, pr = comment.issue, comment.pull_request
        if event == "issue_comment" and intent == "review" and issue and issue.pull_request:
            number, root = issue.number, None
        elif (
            event == "pull_request_review_comment"
            and intent in {"explain", "fix"}
            and pr
            and comment.comment.in_reply_to_id
        ):
            number, root = pr.number, comment.comment.in_reply_to_id
        else:
            return Delivery(**fields)
        return Delivery(
            **fields,
            pr_number=number,
            private=comment.repository.private,
            command=intent,
            comment_id=comment.comment.id,
            root_comment_id=root,
            command_user_id=comment.sender.id,
            command_login=comment.sender.login,
        )
    if event == "installation" and action == "deleted":
        UninstallEvent.model_validate_json(body)
        return Delivery(**fields, removes_access=True)
    if event == "pull_request_review_thread" and action in {"resolved", "unresolved"}:
        if not envelope.installation or not envelope.repository:
            return Delivery(**fields)
        payload = ThreadEvent.model_validate_json(body)
        comments = payload.thread.get("comments")
        if isinstance(comments, list) and comments:
            root = ThreadComment.model_validate(comments[0])
            if root.in_reply_to_id is None:
                return Delivery(
                    **fields,
                    pr_number=payload.pull_request.number,
                    command=action,
                    private=payload.repository.private,
                    root_comment_id=root.id,
                    updated_at=payload.updated_at,
                )
    if event == "installation_repositories" and action == "removed":
        removed = RepositoriesRemovedEvent.model_validate_json(body)
        return Delivery(
            **fields,
            removes_access=True,
            removed_repo_ids=tuple(repo.id for repo in removed.repositories_removed),
        )
    return Delivery(**fields)
