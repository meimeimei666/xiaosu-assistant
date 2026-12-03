#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
exec uv run --frozen uvicorn app.web.reader:create_reader --factory --host "${READER_HOST:-0.0.0.0}" --port "${READER_PORT:-8010}" --no-access-log
