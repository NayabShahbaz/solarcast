# D2: what's left, and who does it

Status as of **2026-12-04**, checked against `main` at `77bd6ab` (PR #8). Tick items off in a PR
as they're done. Sources: the course's Phase 2 brief and the team's D2 work division.

Links for the PDF:
- GitHub: https://github.com/NayabShahbaz/solarcast
- DagsHub (data + MLflow): https://dagshub.com/NayabShahbaz/solarcast
- MLflow UI: https://dagshub.com/NayabShahbaz/solarcast.mlflow
- Live endpoint / UI: **not deployed yet** (Member 3)

## D2 requirements at a glance

| # | Requirement (Phase 2 brief) | Status | Owner |
|---|---|---|---|
| 1 | REST API with `/predict` and `/health` | ❌ `/predict` returns placeholder zeros; `predict.py` is `NotImplementedError`; the request schema still has `future_weather` (the agreed contract has none) | **Member 2** |
| 1b | Simple dashboard (recommended) | ⚠️ Streamlit skeleton; doesn't call the API yet | **Member 3** |
| 2 | Dockerfile + `docker-compose.yml`: full stack runs with one command | ⚠️ pipeline image ✅ fixed and tested (Member 1). API and dashboard images: same site-packages path problem, untested; compose never run from a clean checkout | **Member 3** (API, dashboard), Member 1 ✅ (pipeline) |
| 3 | GitHub Actions: lint + pytest + build/push or deploy **on every push** | ⚠️ CI runs ruff + pytest on PRs and pushes to `main`. No image build; `cd.yml` only prints "CD not configured yet" | **Member 3** |
| 4 | Cloud deployment with a live, testable link | ❌ not started (`infra/aws/README.md` is a template) | **Member 3**, Member 2 helps |
| 5 | Monitoring: latency, error rate, drift (Evidently), retraining hook | ⚠️ drift ✅, retraining hook ✅, evidence ✅ (Member 1). Request latency and error logs: not yet (needs the real API) | Member 1 ✅, **Member 2** (service logs), **Member 3** (CloudWatch / log volume) |
| 6 | Architecture diagram: DVC storage, MLflow registry, API containers, CI/CD, monitoring | ⚠️ Member 1's monitoring/retraining part is drawn ([monitoring_diagram.png](monitoring_diagram.png)); the full diagram isn't | **Member 3** |
| 7 | Public GitHub repo, pushed before the deadline | ⚠️ check the repo is public | **Member 3** |
| 8 | ZIP `23L-3008_23L-1018_23L-0565_Phase2.zip` with `requirements.txt` | ❌ there's no `requirements.txt` (only `requirements-models.txt`, a Windows `pip freeze` with `pywin32`) | **Member 3**, with Member 2's exact model deps |
| 9 | PDF, 3–4 pages: links, diagram, screenshots (passing CI/CD, running containers, monitoring/logs, live API/UI output), project write-up | ⚠️ monitoring screenshots + logs ready ([monitoring_evidence.md](monitoring_evidence.md)) | **Member 3** compiles, everyone supplies |

## Shared contracts (agree before coding)

| Contract | Status |
|---|---|
| Model version | ❌ **No `@production` model exists**, so the API has nothing to load. The D2 plan says to start with the existing registered TFT: promote one by hand (`python -m solarcast.models.promote --run-id <id> --first`) and record the version. Note that in `eval.json` the baseline (MAE 0.4566) beats the TFT (0.4665) |
| API request | ⚠️ Member 1's side is done: 168 checked, contiguous hours plus site details, sample in `tests/fixtures/history_request_lahore_pvgis_01.json`. The API schema must drop `future_weather` |
| API response | ⚠️ the shape is right (24 × p10/p50/p90 kWh + `model_version`); the values are placeholders |
| Forecast start | ✅ local midnight in Lahore (19:00 UTC), as in training (`data/history.py`) |
| Runtime files | ⚠️ documented in [monitoring_evidence.md §5](monitoring_evidence.md). Still needed: Member 3's volume/log config, and a forecast log volume shared by the API and the pipeline |
| Secrets | ✅ names in `.env.example`, values kept private |
| Deployment | ❌ one cloud target not chosen yet (AWS ECR + EC2 planned). The API image needs enough memory for CPU torch |

## Integration milestones

| Milestone | Members | Status |
|---|---|---|
| 1. Local inference: the saved TFT predicts from the agreed history file | 1 + 2 | ⚠️ history file ready; inference not written |
| 2. Local API: `/health` and `/predict` work, tests pass | 2 | ❌ |
| 3. Container stack: a fresh checkout starts with one compose command | 2 + 3 | ❌ |
| 4. Monitoring: requests generate logs; drift report and retraining hook work | 1 + 2 + 3 | ⚠️ drift + hook ✅; request logs ❌ |
| 5. Cloud delivery: a public endpoint serves the selected model | 3 (+2) | ❌ |
| 6. Final submission: public repo, ZIP and report agree | all | ❌ |

---

## Member 1 (Nayab): nearly done

Done (all on `main`):
1. Fresh-environment check of the whole pipeline: [repro_check.md](repro_check.md).
2. Inference-ready 168-hour history, checked and labelled simulated: `data/history.py`. Since
   PR #8, forecast hours are kept out of the recent file and missing hours are backfilled.
3. Drift monitoring: same-season reference, daylight only, calibrated thresholds, a machine-readable
   summary with periods and decision ([data_workflow.md §6](../data_workflow.md#6-how-retraining-is-triggered)).
4. Retraining hook: drift → `dvc repro` training stages → promotion gate. `@production` changes only
   if the new model is no worse. `--dry-run` for demos.
5. Monitoring evidence for Member 3: [monitoring_evidence.md](monitoring_evidence.md) (screenshots,
   trigger logs, logic, Docker paths). Reports are uploaded to the DagsHub bucket `monitoring/`.

Left:
- [x] **Pipeline Docker image**: fixed and tested in the container with the compose Prefect
      server (daily ingestion, demo trigger, real check). See
      [monitoring_evidence.md §5](monitoring_evidence.md).
- [x] **Pin pyarrow**: done, `pyarrow>=19,<20` in `pyproject.toml` (mlflow 2.22.5 already forced it). `data-v1` is not re-recorded.
- [ ] **Forecast-error monitoring:** once the API writes
      `data/interim/forecasts/<site>_<date>.parquet`, check that `errors.py` picks it up, then
      set `monitoring.mae_threshold_kwh` from the first production model's test MAE.
- [ ] **A real retraining run** (not a dry run), once `@production` exists and with Member 2's
      agreement: it registers a new version in the shared registry.
- [x] **Report section:** D2 added to [nayab_part.md](nayab_part.md) (Sections 7–12), and the
      monitoring part of the diagram: [monitoring_diagram.md](monitoring_diagram.md) / `.png`.
- [ ] **Last check:** fresh clone of `main` → install → `dvc pull` → `pytest` → `docker compose up`,
      just before submission.

## Member 2 (Samiha): model serving and API

No D2 commits yet. From the work division:
- [ ] **Load the saved TFT** on CPU, once at start-up, with the saved preprocessing (no refitting).
      Expose its version. Agree with Member 3: download artifacts at start-up, or prepare an
      artifact directory.
- [ ] **`predict()`**: 168 contiguous hours → per-kW as in training → future calendar features →
      24 quantile forecasts → kWh, with the same clipping and quantile order as evaluation.
      **No future weather** (`src/solarcast/models/predict.py` still takes `future_weather`).
- [ ] **Endpoints:** `POST /predict` (agreed request: drop `future_weather` from
      `api/schemas.py`), `GET /health` not "ready" if loading failed, keep `/model-info`.
- [ ] **Tests:** 24 forecasts, timestamps match the day, finite and ordered quantiles, missing
      hours / short history / bad capacity rejected, model-load failure, one smoke test with the
      real model.
- [ ] **Structured logs:** request id, model version, duration, success/failure, error category.
- [ ] **Forecast log** for monitoring: write every served forecast to
      `data/interim/forecasts/<site>_<YYYY-MM-DD>.parquet` (`timestamp, p10_kwh, p50_kwh,
      p90_kwh, model_version`).
- [ ] With the team: **choose and promote the first `@production`** model.
- [ ] Give Member 3 the exact Linux dependencies (for `requirements.txt` and the API image).

## Member 3 (Izza): containers, CI/CD, deployment, submission

No D2 commits yet. From the work division and the brief:
- [ ] **API image:** CPU torch, health check, model artifact directory. It installs the package
      into site-packages, so `config.py` finds the wrong root: add `ENV SOLARCAST_ROOT=/app` (as
      `docker/pipeline.Dockerfile` does) or install with `pip install -e .`. Same for the dashboard image.
- [ ] **Compose:** volumes for models, logs and the forecast log (`./data/interim/forecasts`
      shared by the API and pipeline). `docker compose up --build` must work **from a clean
      checkout**.
- [ ] **Dashboard:** call the real API, show the 24-hour forecast + interval and the model
      version, and show the monitoring summary (`reports/monitoring/latest.json`; it's mounted
      read-only already).
- [ ] **CI/CD:** add a container build to CI. In `cd.yml`, push the image and deploy from `main`,
      with credentials in GitHub secrets.
- [ ] **Deploy:** enough memory for CPU torch; the same image as tested locally. Check `/health`
      and a real `/predict`, then check the logs after one good and one invalid request.
- [ ] **`requirements.txt`** (Linux, pinned), a README pass, and confirm the repo is public.
- [ ] **Diagram, 3–4 page PDF, ZIP.** Exclude raw data, weights, `.git`, venv, caches, `.env`,
      `.dvc/config.local`. Include `.env.example` and the artifact instructions.

## Screenshots the PDF needs

| Screenshot | From | Ready? |
|---|---|---|
| Passing CI/CD run | Member 3 | ❌ |
| Running containers (`docker compose ps`) | Member 3 | ❌ |
| Monitoring / logs: drift report, retrain trigger log | Member 1 | ✅ `docs/report/evidence/` |
| Service logs (latency, errors) | Member 2 + 3 | ❌ |
| Live API output (`/predict`) and UI | Member 3 | ❌ |
| MLflow registry with the served version | Member 2 | ⚠️ D1 screenshot shows Staging; retake once `@production` is set |
