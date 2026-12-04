# [Member 1] Pipeline image for the Prefect flows: daily ingestion, monitoring and retraining.
#   docker compose --profile pipeline up --build
#
# Retraining runs `dvc repro` on the training stages inside this container, so the image carries
# the DVC pipeline definition (dvc.yaml, dvc.lock, .dvc/config, .dvcignore). There is no git
# repo in the image: DVC runs with core.no_scm. Secrets are never baked in: the DagsHub token
# comes from .env at start-up (docker/pipeline-entrypoint.sh). Data, models, reports and
# dvc.lock are mounted from the host (docker-compose.yml), so results outlive the container.
FROM python:3.11-slim

WORKDIR /app
# SOLARCAST_ROOT: the package is installed into site-packages; paths must point at /app.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 SOLARCAST_ROOT=/app

# Dependencies first (cached layer). The versions are the ones the registered models were
# trained with and the fresh-environment check passed with (docs/report/repro_check.md);
# mlflow 2.22.5 keeps pyarrow below 20, as in the team environment.
# uv, not pip: pip's resolver backtracks for hours over the boto3/botocore versions that
# dvc-s3 and mlflow both constrain; uv resolves the same set in seconds.
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install uv \
 && uv pip install --system ".[data,train]" "torch==2.5.1+cpu" "lightning==2.5.0" \
        "pytorch-forecasting==1.3.0" "mlflow==2.22.5" "scikit-learn==1.7.2" \
        --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match

# Project files the flows and `dvc repro` read. requirements-models.txt is a DVC dependency of
# the training stages: without it they'd look changed and `dvc repro` would retrain.
COPY params.yaml dvc.yaml dvc.lock .dvcignore requirements-models.txt ./
COPY configs ./configs
COPY .dvc/config ./.dvc/config
RUN dvc config --local core.no_scm true

COPY docker/pipeline-entrypoint.sh /usr/local/bin/pipeline-entrypoint.sh
ENTRYPOINT ["sh", "/usr/local/bin/pipeline-entrypoint.sh"]
CMD ["python", "-m", "solarcast.flows.schedules"]
