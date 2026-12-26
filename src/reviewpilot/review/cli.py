import argparse
import os
from pathlib import Path

from pydantic import TypeAdapter

from reviewpilot.context.budget import offline_counter
from reviewpilot.context.pipeline import build_context
from reviewpilot.review.engine import Report, run_review
from reviewpilot.review.fixture import FAKE_COUNTER, CartFixture, fake_fixture_provider
from reviewpilot.review.groq import GroqFreeProvider
from reviewpilot.review.provider import GROQ_FREE_MODELS, GROQ_MODEL, ProviderError
from reviewpilot.review.quota import Limits, Quota


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the ReviewPilot cart fixture in local preview"
    )
    parser.add_argument("--fixture", type=Path, default=Path("tests/fixtures/cart_context.json"))
    parser.add_argument("--provider", choices=("fake", "groq"), default="fake")
    parser.add_argument("--groq-model", choices=sorted(GROQ_FREE_MODELS), default=GROQ_MODEL)
    parser.add_argument("--compact-evidence", action="store_true")
    parser.add_argument("--confirm-free-account", action="store_true")
    parser.add_argument("--approve-public-fixture", action="store_true")
    parser.add_argument("--quota-db", type=Path, default=Path(".local/groq-quota.sqlite3"))
    parser.add_argument("--requests-minute", type=int, default=10)
    parser.add_argument("--requests-day", type=int, default=100)
    parser.add_argument("--tokens-minute", type=int, default=8000)
    parser.add_argument("--tokens-day", type=int, default=70_000)
    parser.add_argument("--input-minute", type=int, default=8000)
    parser.add_argument("--output-minute", type=int, default=8000)
    args = parser.parse_args()
    hosted = args.provider == "groq"
    if args.compact_evidence and not hosted:
        parser.error("--compact-evidence requires --provider groq")
    quota = None
    try:
        fixture = CartFixture(args.fixture)
        counter = offline_counter()
        if not hosted and counter.unit != "o200k_harmony":
            counter = FAKE_COUNTER
        context = build_context(fixture, counter=counter)
        if hosted:
            if not args.approve_public_fixture or not args.confirm_free_account:
                raise ProviderError("public_fixture_or_free_account_unconfirmed")
            if counter.unit != "o200k_harmony":
                raise ProviderError("matching_tokenizer_required")
            key = os.environ.get("GROQ_API_KEY", "")
            key_file = Path(".local/groq-api-key.txt")
            if not key and key_file.is_file():
                key = key_file.read_text(encoding="utf-8").strip()
            provider = GroqFreeProvider(key, verified_free_account=True, model=args.groq_model)
            args.quota_db.parent.mkdir(parents=True, exist_ok=True)
            quota = Quota(
                args.quota_db,
                Limits(
                    args.requests_minute,
                    args.requests_day,
                    args.tokens_minute,
                    args.tokens_day,
                    args.input_minute,
                    args.output_minute,
                ),
            )
            provider.verify_model()
        else:
            provider = fake_fixture_provider()
        report = run_review(
            context,
            provider,
            counter=counter,
            quota=quota,
            approved_public_source=hosted,
            pilot_protocol=args.compact_evidence,
        )
    except ProviderError as error:
        parser.exit(2, f"ReviewPilot could not start: {error.code}\n")
    except (ValueError, OSError):
        parser.exit(2, "ReviewPilot could not load the fixture, tokenizer, or local settings\n")
    print(TypeAdapter(Report).dump_json(report, indent=2).decode("utf-8"))
    if report.status == "incomplete":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
