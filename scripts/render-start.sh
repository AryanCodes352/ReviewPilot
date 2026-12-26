#!/usr/bin/env bash
set -euo pipefail

export TIKTOKEN_ENCODINGS_BASE="$PWD/.vocab"
uv run --locked --no-sync alembic upgrade head
exec uv run --locked --no-sync uvicorn reviewpilot.hosted:hosted_app --factory \
  --host 0.0.0.0 --port "$PORT" --workers 1 --proxy-headers --forwarded-allow-ips '*' \
  --timeout-graceful-shutdown 15
