# [Member 3] Dashboard image: Streamlit UI that calls the API (API_URL). No model inside.
#   docker build -f docker/dashboard.Dockerfile -t solarcast-dashboard .
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8501 \
    API_URL=http://api:8000 \
    REPORTS_DIR=/app/reports

WORKDIR /app

# No model libraries here, so no training version lock (it would hold numpy back for pyarrow).
COPY pyproject.toml README.md ./
RUN mkdir -p src/solarcast && touch src/solarcast/__init__.py \
 && pip install ".[dashboard]" \
 && pip uninstall -y solarcast && rm -rf build src

# Editable install so solarcast.config.ROOT is /app (configs/, reports/ resolve correctly).
COPY src ./src
COPY params.yaml ./
COPY configs ./configs
# Only reports/eval.json passes .dockerignore: the accuracy tab works in the cloud too. Locally,
# docker-compose mounts ./reports over this folder, which adds the monitoring summary.
COPY reports ./reports
RUN pip install --no-deps -e .

RUN useradd --create-home --uid 1000 app \
 && mkdir -p "$REPORTS_DIR" \
 && chown -R app:app /app
USER app

EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/_stcore/health' % os.environ.get('PORT','8501'), timeout=4)"

CMD ["sh", "-c", "exec streamlit run src/solarcast/dashboard/app.py --server.port=${PORT} --server.address=0.0.0.0 --server.headless=true --browser.gatherUsageStats=false --client.toolbarMode=viewer"]
