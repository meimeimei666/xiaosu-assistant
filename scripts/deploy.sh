#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export HOST=0.0.0.0
mkdir -p "${DATA_DIR:-data}" "${LOG_DIR:-logs}"
if [[ -n "${CLOUD_MIGRATION_URL:-}" && ! -f "${DATA_DIR:-data}/.cloud-migration-imported" ]]; then
  if [[ -z "${CLOUD_MIGRATION_TOKEN:-}" ]]; then
    echo "CLOUD_MIGRATION_TOKEN is required when CLOUD_MIGRATION_URL is set" >&2
    exit 1
  fi
  archive="$(mktemp)"
  trap 'rm -f "$archive"' EXIT
  uv run python -m scripts.fetch_cloud_data "$CLOUD_MIGRATION_URL" "$CLOUD_MIGRATION_TOKEN" "$archive"
  uv run python -m scripts.import_cloud_data "$archive"
  touch "${DATA_DIR:-data}/.cloud-migration-imported"
  rm -f "$archive"
  trap - EXIT
fi
exec uv run --frozen --no-dev python -m app.main
