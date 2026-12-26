#!/usr/bin/env bash
set -euo pipefail

python -m pip install --disable-pip-version-check 'uv==0.12.0'
uv sync --locked --no-dev

mkdir -p .vocab
curl --fail --silent --show-error --max-time 45 --retry 2 \
  https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken \
  --output .vocab/o200k_base.tiktoken
printf '%s  %s\n' '446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d' \
  '.vocab/o200k_base.tiktoken' | sha256sum --check
