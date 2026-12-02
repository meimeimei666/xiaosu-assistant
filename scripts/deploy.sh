#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export HOST=0.0.0.0
exec uv run --frozen --no-dev python -m app.main
