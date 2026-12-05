# [Member 3] API image: FastAPI + the trained TFT on CPU.
#   docker build -f docker/api.Dockerfile -t solarcast-api .
#
# No data, model files or secrets are baked in:
#   - the model is downloaded at startup from DagsHub MLflow (MLFLOW_* variables passed at run
#     time, see .env.example) and cached under /app/models/serving (MODEL_DIR, a volume)
#   - logs go to API_LOG_DIR (/app/logs, a volume) and to stdout
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8000 \
    MODEL_DIR=/app/models \
    API_LOG_DIR=/app/logs \
    REPORTS_DIR=/app/reports

WORKDIR /app

# 1) Dependencies first (cached layer): CPU-only PyTorch, pinned to the versions used in training.
COPY pyproject.toml README.md docker/serve-constraints.txt ./
RUN mkdir -p src/solarcast && touch src/solarcast/__init__.py \
 && pip install --extra-index-url https://download.pytorch.org/whl/cpu \
        -c serve-constraints.txt ".[api,serve]" \
 && pip uninstall -y solarcast && rm -rf build src

# 2) Application code (changes often, cheap layer). Editable install: the code runs from /app/src,
#    so solarcast.config.ROOT is /app and params.yaml, configs/ and reports/ resolve correctly.
COPY src ./src
COPY params.yaml ./
COPY configs ./configs
RUN pip install --no-deps -e .

# Run as a non-root user (uid 1000, which Hugging Face Spaces also uses).
RUN useradd --create-home --uid 1000 app \
 && mkdir -p "$MODEL_DIR" "$API_LOG_DIR" "$REPORTS_DIR" /app/data/interim/forecasts \
 && chown -R app:app /app
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','8000'), timeout=4)"

CMD ["sh", "-c", "exec uvicorn solarcast.api.main:app --host 0.0.0.0 --port ${PORT}"]
