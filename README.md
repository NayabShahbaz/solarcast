# SolarCast

![CI](https://github.com/NayabShahbaz/solarcast/actions/workflows/ci.yml/badge.svg)

**Links:** [GitHub](https://github.com/NayabShahbaz/solarcast) ·
[DagsHub (data + DVC)](https://dagshub.com/NayabShahbaz/solarcast) ·
[MLflow experiments](https://dagshub.com/NayabShahbaz/solarcast.mlflow) ·
**Live:** website `https://<HF_SPACE_OWNER>-solarcast-web.hf.space`,
API `https://<HF_SPACE_OWNER>-solarcast-api.hf.space` (filled in after the first deploy; see
[infra/huggingface/README.md](infra/huggingface/README.md))

Day-ahead **hourly** solar generation forecasts (kWh) for net-metered rooftop systems in Lahore,
built as a reproducible, tested and monitored ML pipeline. Data versions (DVC) and experiments
(MLflow) live on DagsHub; the FastAPI service and the website run in Docker and are deployed to
Hugging Face Spaces by GitHub Actions.

**Team (BCS-7A):**

| Member | Name | Roll no. | Owns |
|---|---|---|---|
| 1 | Nayab Shahbaz | 23L-3008 | Data ingestion, Pandera validation, DVC + DagsHub, Prefect flows, Evidently monitoring |
| 2 | Samiha Hamid | 23L-1018 | Features, baselines + TFT models, evaluation, MLflow tracking + model registry |
| 3 | Izza Fatima | 23L-0565 | FastAPI service, CI (GitHub Actions), Docker/deployment, dashboard, README + report |

```
NASA POWER / Open-Meteo / PVGIS / inverter CSV
        │  Prefect (daily)            ── Member 1
        ▼
   raw (DVC) ──► Pandera validate ──► preprocess ──► processed (DVC on DagsHub)
        │
        ▼                              ── Member 2
   windows + features ──► baselines / Chronos-Bolt / TFT ──► MLflow registry
        │  promotion gate
        ▼                              ── Member 3
   GitHub Actions CI ──► Docker (CPU) API + website ──► GHCR ──► Hugging Face Spaces
        │
        ▼                              ── Member 1 + 3
   Evidently drift + errors ──► Streamlit dashboard / retraining trigger
```

## Repository layout

```
├── configs/sites.yaml          site coordinates, capacity, simulated vs real
├── params.yaml                 all pipeline/model parameters
├── data/                       raw/ + processed/ via DVC (data/*.dvc); interim/ = daily state
├── src/solarcast/
│   ├── schemas.py              ★ shared data contract (all three review changes)
│   ├── config.py               loads params, sites, .env
│   ├── data/                   M1  ingest/ (open_meteo, pvgis, nasa_power, pv_model, inverter),
│   │                               preprocess, validate (Pandera), storage (DagsHub), pipeline
│   ├── flows/                  M1  Prefect: ingestion, training, retraining, schedules
│   ├── monitoring/             M1  Evidently drift, forecast errors, retrain trigger
│   ├── features/               M2  windows, splits, calendar features
│   ├── models/                 M2  baselines, chronos, tft, train, evaluate, promote, predict
│   ├── api/                    M3  FastAPI /health /model-info /predict
│   └── dashboard/              M3  Streamlit
├── tests/                      pytest (data/, models/, api/, dashboard/, deploy scripts)
├── docker/ + docker-compose.yml   M3 images (api, dashboard, pipeline) + local stack
├── infra/huggingface/          M3  cloud deployment notes (one-time setup, rollback)
├── scripts/                    deploy_hf.py, smoke_test.py, make_submission_zip.py, DVC helpers
├── .github/workflows/          M3  ci.yml (lint, tests, image build), cd.yml (publish + deploy)
├── requirements.txt            pinned Linux/Python 3.11 versions (pyproject.toml is the source)
├── notebooks/                  exploration only — nothing in production imports these
├── reports/                    monitoring output (local; synced to DagsHub)
└── docs/                       data_contract.md, data_workflow.md, report/ (D1/D2 material)
```

> **Data + experiments live on DagsHub:**
> [NayabShahbaz/solarcast](https://dagshub.com/NayabShahbaz/solarcast) holds the DVC remote,
> the daily/monitoring bucket and the MLflow server. The API and website images are published to
> GitHub Container Registry and run on Hugging Face Spaces. Setup: [docs/data_workflow.md](docs/data_workflow.md).

## Reproduce from a fresh clone

Needs Python 3.11 and a DagsHub account (free) with read access to the repo.

```bash
git clone https://github.com/NayabShahbaz/solarcast.git && cd solarcast
py -3.11 -m venv .venv && .venv\Scripts\activate      # macOS/Linux: python3.11 -m venv .venv && source .venv/bin/activate
pip install uv && uv pip install -e ".[data,api,dev,train]"
copy .env.example .env                                 # macOS/Linux: cp; then set DAGSHUB_USER + DAGSHUB_TOKEN
python scripts/configure_dvc_remote.py                 # writes your DagsHub token to .dvc/config.local (git-ignored)
dvc pull                                               # versioned data (tag data-v1) from DagsHub
dvc repro                                              # validate -> train baselines + TFT -> evaluate
```

`dvc repro` logs every training run to [MLflow on DagsHub](https://dagshub.com/NayabShahbaz/solarcast.mlflow);
the main model (Temporal Fusion Transformer) is registered as **`solarcast-tft`** in the MLflow
Model Registry: version 2 was moved to **Staging** for D1, and the API serves the `@production`
alias ([docs/serving_workflow.md](docs/serving_workflow.md)). The Linear Regression baseline is
logged alongside it; test metrics are in `reports/eval.json`.

## Development setup (per member)

Use **Python 3.11** (PyTorch Forecasting / Prefect / Evidently are safest there), and install
with **uv**. Plain pip backtracks for 10+ minutes on this dependency set.

```bash
py -3.11 -m venv .venv             # macOS/Linux: python3.11 -m venv .venv
.venv\Scripts\activate             # macOS/Linux: source .venv/bin/activate
pip install uv
uv pip install -e ".[data,api,dev]"      # everyone; then add your component:
uv pip install -e ".[train]"             # Member 2
uv pip install -e ".[dashboard]"         # Member 3
copy .env.example .env             # macOS/Linux: cp ; set DAGSHUB_USER + DAGSHUB_TOKEN
python scripts/configure_dvc_remote.py   # DagsHub DVC credentials (token stays local)
dvc pull                           # versioned data from DagsHub
pytest
```

## Reproduce the pipeline

The batch pipeline is defined in [`dvc.yaml`](dvc.yaml) as named stages:

```
ingest -> preprocess -> validate -> train_baseline, train_tft -> evaluate
```

```bash
dvc repro            # run every stage whose code, params or inputs changed
dvc repro --force    # rebuild the full pipeline from scratch (re-downloads source data)
dvc dag              # show the stage graph
dvc metrics show     # validation and evaluation metrics
dvc push             # share outputs via DagsHub, then commit dvc.lock
```

`validate` exits non-zero on any failed data check, so no model is trained on bad data.
All parameters live in [`params.yaml`](params.yaml). Experiments are tracked on
[DagsHub MLflow](https://dagshub.com/NayabShahbaz/solarcast.mlflow).
Data details: [docs/data_workflow.md](docs/data_workflow.md) and
[docs/data_contract.md](docs/data_contract.md).

## Getting the model artifacts

Model files are never in git, the ZIP or the Docker images. There are two ways to get them:

1. **Automatic (default).** Put a DagsHub user and token with read access in `.env`
   (`DAGSHUB_USER`, `DAGSHUB_TOKEN`). At start-up the API resolves
   `models:/solarcast-tft@production` (version 2, run `01505375cdb648d7ba27943b8678008f`) on
   [DagsHub MLflow](https://dagshub.com/NayabShahbaz/solarcast.mlflow) and downloads
   `checkpoint/model.ckpt` and `checkpoint/dataset_parameters.pt` into `models/serving/`
   (the `model_artifacts` volume in Docker).
2. **Prepared folder (offline).** Set `MODEL_ARTIFACT_DIR` to a folder holding `model.ckpt`,
   `dataset_parameters.pt` and `run.json`. `dvc pull` also restores the training outputs under
   `models/`.

Details: [docs/serving_workflow.md](docs/serving_workflow.md).

## Run the service with Docker

One command starts the API (http://localhost:8000) and the dashboard (http://localhost:8501).
It works from a fresh clone; `.env` is optional and only needed for the API to download the
registered model from DagsHub MLflow.

```bash
docker compose up --build                       # API + dashboard
docker compose --profile pipeline up --build    # ... plus Prefect (:4200) and the pipeline worker
docker compose --profile offline up mlflow      # local MLflow (:5000), only when working offline
```

- Images use CPU-only PyTorch. `docker/serve-constraints.txt` pins the model libraries to the
  versions used in training, so the saved TFT loads exactly as trained.
- No data, model files or secrets are copied into the images (`.dockerignore`). The downloaded
  model is cached in the `model_artifacts` volume (`/app/models`), logs go to `api_logs`
  (`API_LOG_DIR=/app/logs`), and the forecast log to `./data/interim/forecasts` for monitoring.
- Both containers have health checks; `docker compose ps` shows `healthy` when they are ready.
- Check a running API end to end (health, a real forecast, an invalid request that must get 422):
  `python scripts/smoke_test.py http://localhost:8000`

The website asks for the size of the solar system and shows tomorrow's expected output hour by
hour, with a likely range, the sunniest hour and a CSV download. Its other tabs show how accurate
the model was on test data and the latest monitoring result.

## CI/CD and deployment

- **CI** (`.github/workflows/ci.yml`, every push and pull request): `ruff`, `pytest`, then builds
  both Docker images.
- **CD** (`.github/workflows/cd.yml`, only after CI passes on `main`): pushes
  `ghcr.io/nayabshahbaz/solarcast-api` and `solarcast-dashboard` tagged with the commit SHA,
  points the two Hugging Face Spaces at exactly those images (`scripts/deploy_hf.py`), waits until
  they run and smoke-tests the live API. Rollback: run CD by hand with an older SHA as `tag`.
- Credentials (`HF_TOKEN`, `DAGSHUB_USER`, `DAGSHUB_TOKEN`) are GitHub secrets; deployment is
  skipped until the `HF_SPACE_OWNER` variable is set. Details:
  [infra/huggingface/README.md](infra/huggingface/README.md).
- `requirements.txt` pins every package version for Linux + Python 3.11 (CPU PyTorch):
  `pip install -r requirements.txt --extra-index-url https://download.pytorch.org/whl/cpu`.
  `pyproject.toml` remains the source of truth.

## Team workflow
- `main` is protected: no direct pushes. Changes go through a PR with green CI (`test`).
- Each member works on their own branch and opens PRs into `main`: `nayab-space` (Member 1),
  `izza-space` (Member 3); Member 2 picks theirs.
- Changes to `schemas.py`, `models/predict.py` or `api/schemas.py` need review from every affected member.
- Never commit data, model files or `.env` — data goes through DVC (DagsHub), models through MLflow (DagsHub).
