import argparse
import json
import subprocess
from dataclasses import asdict
from pathlib import Path

from reviewpilot.context.git_source import GitSource
from reviewpilot.context.pipeline import build_context


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a local ReviewPilot PR context report")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base", required=True, help="Base branch, tag or commit")
    parser.add_argument("--head", default="HEAD", help="Head branch, tag or commit")
    args = parser.parse_args()
    try:
        report = build_context(GitSource(args.repo, args.base, args.head))
    except subprocess.CalledProcessError as error:
        parser.exit(
            1, f"Git could not read the comparison: {error.stderr.decode(errors='replace')}"
        )
    print(json.dumps(asdict(report), indent=2))


if __name__ == "__main__":
    main()
