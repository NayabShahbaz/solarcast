# D2: what's left, and who does it

Status as of **2026-12-05**, checked against branch `izza-space` (after PR #11, `main` at
`2dd9939`). Tick items off in a PR as they're done. Sources: the course's Phase 2 brief and the
team's D2 work division.

Links for the PDF:
- GitHub: https://github.com/NayabShahbaz/solarcast
- DagsHub (data + MLflow): https://dagshub.com/NayabShahbaz/solarcast
- MLflow UI: https://dagshub.com/NayabShahbaz/solarcast.mlflow
- Live website / API: `https://<HF_SPACE_OWNER>-solarcast-web.hf.space` /
  `https://<HF_SPACE_OWNER>-solarcast-api.hf.space`, live after the one-time setup in
  [infra/huggingface/README.md](../../infra/huggingface/README.md)

## D2 requirements at a glance

| # | Requirement (Phase 2 brief) | Status | Owner |
|---|---|---|---|
| 1 | REST API with `/predict` and `/health` | ✅ real TFT v2 from `@production`, 422 on bad input, 503 until loaded | Member 2 |
| 1b | Simple dashboard (recommended) | ✅ plain-language website: calls the API, 24 h forecast + likely range, model version, monitoring summary | Member 3 |
| 2 | Dockerfile + `docker-compose.yml`: full stack runs with one command | ✅ tested from a fresh clone: both containers healthy, smoke test passed | Member 3, Member 1 (pipeline) |
| 3 | GitHub Actions: lint + pytest + build/push or deploy on every push | ✅ CI on every push/PR: ruff, pytest, image build. CD after CI on `main`: GHCR + Hugging Face + live smoke test | Member 3 |
| 4 | Cloud deployment with a live, testable link | ⚠️ ready in code; needs the one-time setup (HF token, GitHub secrets, public packages) | **Member 3** + **Member 1** (repo admin) |
| 5 | Monitoring: latency, error rate, drift (Evidently), retraining hook | ✅ JSON service logs (latency, status, error category), forecast log, drift, retraining hook | Members 1, 2, 3 |
| 6 | Architecture diagram | ✅ [architecture.png](architecture.png) | Member 3 |
| 7 | Public GitHub repo, pushed before the deadline | ✅ public | Member 3 |
| 8 | ZIP `23L-3008_23L-1018_23L-0565_Phase2.zip` with `requirements.txt` | ✅ `python scripts/make_submission_zip.py` → `dist/`; run it on the final `main` | Member 3 |
| 9 | PDF, 3–4 pages | ⚠️ [D2_report.pdf](D2_report.pdf) built (4 pages); add the live link and cloud screenshots after deployment | Member 3 |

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

All done on `main` ([member2_phase2.md](member2_phase2.md), [serving_workflow.md](../serving_workflow.md)):
- [x] **Load the saved TFT** on CPU, once at start-up, with the saved preprocessing (no refitting).
      Expose its version. Agree with Member 3: download artifacts at start-up, or prepare an
      artifact directory.
- [x] **`predict()`**: 168 contiguous hours → per-kW as in training → future calendar features →
      24 quantile forecasts → kWh, with the same clipping and quantile order as evaluation.
      **No future weather.**
- [x] **Endpoints:** `POST /predict` (agreed request: drop `future_weather` from
      `api/schemas.py`), `GET /health` not "ready" if loading failed, keep `/model-info`.
- [x] **Tests:** 24 forecasts, timestamps match the day, finite and ordered quantiles, missing
      hours / short history / bad capacity rejected, model-load failure, one smoke test with the
      real model.
- [x] **Structured logs:** request id, model version, duration, success/failure, error category.
- [x] **Forecast log** for monitoring: write every served forecast to
      `data/interim/forecasts/<site>_<YYYY-MM-DD>.parquet` (`timestamp, p10_kwh, p50_kwh,
      p90_kwh, model_version`).
- [x] With the team: **choose and promote the first `@production`** model.
- [x] Give Member 3 the exact Linux dependencies (for `requirements.txt` and the API image).

## Member 3 (Izza): containers, CI/CD, deployment, submission

- [x] **API image:** CPU torch, health check, model and log volumes, non-root, no data or secrets.
- [x] **Compose:** `docker compose up --build` works from a clean checkout (evidence in
      `evidence/` and the `*_docker.jpg` screenshots).
- [x] **Website:** calls the real API; tomorrow's forecast with likely range, model version,
      accuracy and monitoring summary, in plain language.
- [x] **CI/CD:** lint, tests and image build on every push/PR; publish + deploy only from `main`
      after CI passes; credentials in GitHub secrets.
- [x] **`requirements.txt`** (Linux, Python 3.11, pinned), README pass, repo is public.
- [x] **Diagram, PDF, ZIP script.**
- [ ] **Deploy:** one-time setup in [infra/huggingface/README.md](../../infra/huggingface/README.md)
      (Member 3 makes the HF token; Member 1 adds the secrets and makes the two packages public).
      Then check `/health`, a real `/predict` and the Space logs after one good and one invalid
      request (CD's smoke test does this).
- [ ] **After deployment:** put the live links and the screenshots (green CI/CD run, live website,
      live `/predict`, Space logs) into `D2_report.html`, rebuild the PDF, build the ZIP from the
      final `main`.

## Screenshots the PDF needs

| Screenshot | From | Ready? |
|---|---|---|
| Passing CI/CD run | Member 3 | ⚠️ CI green on `main`; CD screenshot after deployment |
| Running containers (`docker compose ps`) | Member 3 | ✅ `docker_compose_ps.jpg` |
| Monitoring / logs: drift report, retrain trigger log | Member 1 | ✅ `docs/report/evidence/` |
| Service logs (latency, errors) | Member 2 + 3 | ✅ `api_service_logs_docker.jpg` (local); cloud logs after deployment |
| Live API output (`/predict`) and UI | Member 3 | ⚠️ local ✅ (`website_forecast_docker.jpg`, `api_prediction_local.png`); live after deployment |
| MLflow registry with the served version | Member 2 | ✅ `mlflow_registry_production.png` |
