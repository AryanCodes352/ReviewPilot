import argparse
import json
import os
import time
from pathlib import Path
from uuid import UUID

from jwt import PyJWTError
from sqlalchemy import create_engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from reviewpilot.context.budget import offline_counter
from reviewpilot.events import command_from_body
from reviewpilot.github.client import COMPONENT, GitHubApp, GitHubError, Repository, request
from reviewpilot.jobs.queue import Queue
from reviewpilot.jobs.worker import Worker
from reviewpilot.review.diagnostics import SANDBOX_AI_RULES, SANDBOX_RULES
from reviewpilot.review.engine import run_review
from reviewpilot.review.fixture import FAKE_COUNTER, fake_fixture_provider
from reviewpilot.review.groq import GroqFreeProvider
from reviewpilot.review.provider import FakeProvider, ModelResponse, ProviderError, Usage
from reviewpilot.review.quota import Limits, Quota
from reviewpilot.storage import repositories


class LocalReview(FakeProvider):
    name = "deterministic"
    model = "local"


SANDBOX_QUOTE = "return cart_total(items) + shipping"


def analyzer(args):
    if args.groq_free:
        key = os.environ.get("GROQ_API_KEY", "")
        if not key:
            key = Path(".local/groq-api-key.txt").read_text(encoding="utf-8").strip()
        provider = GroqFreeProvider(key, verified_free_account=True)
        if offline_counter().unit != "o200k_harmony":
            raise ValueError("Set the path to the local GPT-OSS vocabulary")
        provider.verify_model()
        quota = Quota(
            Path(".local/groq-quota.sqlite3"),
            Limits(tokens_day=int(os.environ.get("REVIEWPILOT_GROQ_DAILY_TOKENS", "70000"))),
        )

        def review(context, repository):
            mode = (
                "diagnostics_ai"
                if getattr(args, "diagnostics", False)
                else "python_ai"
                if getattr(args, "python", False)
                else "legacy"
            )
            return run_review(
                context,
                provider,
                quota=quota,
                approved_public_source=repository.hosted_ai_allowed,
                mode=mode,
                diagnostic_rules=SANDBOX_RULES if mode == "diagnostics_ai" else None,
                diagnostic_ai_rules=SANDBOX_AI_RULES,
            )

        return review

    def review(context, _repository):
        if getattr(args, "diagnostics", False):
            return run_review(context, LocalReview(), mode="diagnostics")
        if getattr(args, "python", False):
            return run_review(context, LocalReview(), mode="python")
        evidence = {item.id: item for item in context.budget.review.evidence}
        matches = {
            item_id: (path, line, value)
            for item_id, path, line, value in (
                ("E1", "src/shop/cart.py", 3, "return None"),
                ("E2", "src/shop/cart.py", 3, "return 0"),
                ("E3", "src/shop/checkout.py", 4, "return subtotal(items) + shipping"),
            )
        }
        fixture = args.synthetic_cart and all(
            (item := evidence.get(item_id))
            and item.path == path
            and item.start <= line <= item.end
            and item.lines[line - item.start].strip() == value
            for item_id, (path, line, value) in matches.items()
        )
        sandbox_matches = {
            "E1": (3, "return None"),
            "E2": (3, "return 0"),
            "E3": (8, SANDBOX_QUOTE),
        }
        sandbox = args.synthetic_cart and all(
            (item := evidence.get(item_id))
            and item.path == "tests/test_cart.py"
            and item.start <= line <= item.end
            and item.lines[line - item.start].strip() == value
            for item_id, (line, value) in sandbox_matches.items()
        )
        provider = (
            fake_fixture_provider(caller_line=8, caller_quote=SANDBOX_QUOTE)
            if sandbox
            else fake_fixture_provider()
            if fixture
            else LocalReview(ModelResponse('{"findings":[]}', Usage(0, 0)))
        )
        return run_review(context, provider, counter=FAKE_COUNTER)

    return review


def poll_comments(github, queue, repository, number):
    for path, allowed in (
        (f"/issues/{number}/comments", {"review"}),
        (f"/pulls/{number}/comments", {"explain", "fix"}),
    ):
        for page in github.pages(path):
            for item in page:
                command = command_from_body(item.get("body") or "")
                root = item.get("in_reply_to_id")
                if (
                    command in allowed
                    and (command == "review" or root)
                    and (item.get("user") or {}).get("type") == "User"
                ):
                    queue.enqueue(repository, number, comment=item, command=command, root=root)


def main():
    parser = argparse.ArgumentParser(description="Run ReviewPilot only on the approved sandbox PR")
    parser.add_argument("--repository", required=True, help="owner/reviewpilot-sandbox")
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--publish", action="store_true", help="Enable writes on this sandbox PR")
    parser.add_argument("--allow-sandbox", action="store_true", help="Register this repo locally")
    parser.add_argument("--replay", type=UUID, help="Reconcile a dead job on this sandbox PR")
    parser.add_argument(
        "--enqueue", action="store_true", help="Request one review of the current PR"
    )
    parser.add_argument("--poll-comments", action="store_true")
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--synthetic-cart", action="store_true")
    parser.add_argument("--python", action="store_true", help="Use the scoped Python reviewer")
    parser.add_argument(
        "--diagnostics", action="store_true", help="Review new Ruff/Pyright diagnostics"
    )
    parser.add_argument(
        "--groq-free",
        action="store_true",
        help="Use an independently verified Groq Free account and approved source",
    )
    args = parser.parse_args()
    parts = args.repository.split("/")
    if (
        len(parts) != 2
        or not COMPONENT.fullmatch(parts[0])
        or parts[0] in {".", ".."}
        or parts[1] != "reviewpilot-sandbox"
        or args.pr < 1
    ):
        parser.error("Specify a positive PR number in the approved owner/reviewpilot-sandbox")
    if (args.enqueue or args.poll_comments or args.loop or args.replay) and not args.publish:
        parser.error("--publish is required to consume or add jobs")
    if args.groq_free and args.synthetic_cart:
        parser.error("Choose one review provider")
    if sum((args.diagnostics, args.python, args.synthetic_cart)) > 1:
        parser.error("Choose a single review mode")
    if args.diagnostics and args.groq_free and not os.environ.get("REVIEWPILOT_PYRIGHT_JS"):
        parser.error("Install pinned Pyright before enabling sandbox diagnostic inference")
    try:
        app_id = os.environ.get("REVIEWPILOT_GITHUB_APP_ID")
        if not app_id:
            app_id = Path(".local/github-app-id.txt").read_text(encoding="utf-8").strip()
        key_path = Path(
            os.environ.get("REVIEWPILOT_GITHUB_PRIVATE_KEY_FILE", ".local/github-app.pem")
        )
        app = GitHubApp(int(app_id), key_path.read_bytes())
        owner, name = parts
        repo = request("GET", f"/repos/{owner}/{name}", "")
        if repo.get("private") is not False or repo.get("full_name", "").lower() != (
            args.repository.lower()
        ):
            raise ValueError("The repository must be the approved public sandbox")
        installation = app.app_request("GET", f"/repos/{owner}/{name}/installation")
        if installation.get("repository_selection") != "selected":
            raise ValueError("Install the App on selected repositories only")
        scope = Repository(repo["id"], installation["id"], owner, name, args.groq_free)
        github = app.repo(scope)
        pull = github.pull(args.pr)
        print(
            json.dumps(
                {
                    "repository": args.repository,
                    "repository_id": scope.repo_id,
                    "installation_id": scope.installation_id,
                    "pr": args.pr,
                    "head": pull.head,
                    "app_bot": app.bot_login,
                    "publish": args.publish,
                }
            ),
            flush=True,
        )
        if not args.publish and not args.allow_sandbox:
            return
        url = os.environ["REVIEWPILOT_DATABASE_URL"]
        engine = create_engine(url, pool_pre_ping=True)
        with engine.begin() as conn:
            if args.allow_sandbox:
                conn.execute(
                    insert(repositories)
                    .values(
                        repo_id=scope.repo_id,
                        installation_id=scope.installation_id,
                        owner=scope.owner,
                        name=scope.name,
                        enabled=True,
                        public=True,
                    )
                    .on_conflict_do_nothing()
                )
            configured = (
                conn.execute(
                    select(repositories).where(
                        repositories.c.repo_id == scope.repo_id,
                    )
                )
                .mappings()
                .one_or_none()
            )
            if (
                not configured
                or not configured["enabled"]
                or not configured["public"]
                or configured["installation_id"] != scope.installation_id
                or (configured["owner"], configured["name"]) != (scope.owner, scope.name)
                or (args.groq_free and not configured["hosted_ai_allowed"])
            ):
                raise ValueError("The matching sandbox must be enabled in the local allowlist")
        queue = Queue(engine)
        try:
            if not args.publish:
                return
            worker = Worker(queue, app, analyzer(args))
            if args.enqueue:
                queue.enqueue(scope, args.pr)
            if args.replay and not queue.replay(scope, args.pr, args.replay):
                raise ValueError("Replay requires a dead job from this sandbox PR")
            while True:
                if args.poll_comments:
                    poll_comments(github, queue, scope, args.pr)
                while state := worker.run_once(scope.repo_id, scope.installation_id, args.pr):
                    print(state, flush=True)
                    if state == "lease_lost":
                        break
                if not args.loop:
                    break
                time.sleep(30)
        finally:
            engine.dispose()
    except (
        OSError,
        ValueError,
        KeyError,
        ProviderError,
        GitHubError,
        PyJWTError,
        SQLAlchemyError,
    ) as error:
        # Only surface safe classifications. Never print provider data or settings.
        code = (
            str(error) if isinstance(error, (GitHubError, ProviderError)) else type(error).__name__
        )
        parser.exit(2, f"ReviewPilot worker could not continue ({code}). Check local settings.\n")


if __name__ == "__main__":
    main()
