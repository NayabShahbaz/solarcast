#!/bin/sh
# [Member 1] Start-up for the pipeline container (docker/pipeline.Dockerfile).
#  1. DVC remote credentials from the environment (.env), written to .dvc/config.local inside
#     the running container only, never into the image.
#  2. If the processed dataset isn't there (a fresh server), `dvc pull` the versioned data,
#     models and evaluation outputs. Without it no flow can run, so fail loudly.
set -e
cd /app

if [ -n "$DAGSHUB_TOKEN" ]; then
  dvc remote modify --local origin access_key_id "$DAGSHUB_TOKEN"
  dvc remote modify --local origin secret_access_key "$DAGSHUB_TOKEN"
else
  echo "pipeline: DAGSHUB_TOKEN not set - DVC pull/push and bucket uploads are off" >&2
fi

if [ ! -f data/processed/hourly.parquet ]; then
  echo "pipeline: data/processed/hourly.parquet missing - running dvc pull"
  if ! dvc pull; then
    echo "pipeline: dvc pull failed - set DAGSHUB_* in .env, or run dvc pull on the host" >&2
    exit 1
  fi
fi

exec "$@"
