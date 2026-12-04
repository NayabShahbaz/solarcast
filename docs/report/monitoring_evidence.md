# Monitoring evidence (D2, Member 1 → Member 3)

Monitoring evidence for the report and the Docker setup: the drift report, the logs that
show the retraining trigger, how the monitoring logic works, and the runtime paths and
environment settings the pipeline container needs. Full reference:
[data_workflow.md §6](../data_workflow.md#6-how-retraining-is-triggered).

## 1. Evidence files

| File | What it shows |
|---|---|
| [evidence/drift_report.png](evidence/drift_report.png) | Evidently drift report for `lahore_pvgis_01`, real run (`reports/monitoring/drift_lahore_pvgis_01.html`) |
| [evidence/drift_report_demo.png](evidence/drift_report_demo.png) | the same report for the `--demo-drift` run: 5 of 6 columns drifted |
| [evidence/retrain_trigger_demo.log](evidence/retrain_trigger_demo.log) | `retraining_flow --demo-drift --dry-run`: controlled smog-like shift → drift → **`RETRAIN TRIGGERED`** |
| [evidence/retrain_check_real.log](evidence/retrain_check_real.log) | `retraining_flow --dry-run` on real recent data → **`RETRAIN NOT TRIGGERED`**, with the reason |

`--dry-run` makes the trigger decision and logs it, but never trains or touches the
model registry. Without it, a triggered run calls `training_flow` and then the promotion
gate. The logs were made with DagsHub uploads switched off, so they changed local files only.

## 2. Monitoring logic in plain words

1. **What is compared.** The last 14 days of weather inputs (Open-Meteo) are compared with
   the **same season** in the training years 2020–2022: the same dates ±14 days. Late
   November is compared with late November, not with the whole year.
2. **Daylight only.** Night hours (GHI below the night threshold) are left out on both
   sides. They are all zeros, so they would hide real drift. Hours after the run time
   (the rest of today, which comes from the forecast) are also left out.
3. **Per column.** Evidently's normed Wasserstein distance is computed for each of the six
   inputs (GHI, GTI, temperature, cloud cover, humidity, wind).
4. **Calibrated thresholds.** Each column's threshold is the 95th percentile of the same
   score on *normal* past windows: the same dates in 2020–2023, shifted by 0, ±7 and ±14
   days, never below 0.1. A column counts as drifted only if it differs more than ordinary
   year-to-year weather does.
5. **Site drift.** The site has drifted when **more than half** of the columns drifted
   (share > 0.5).
6. **Retrain trigger.** Drift must hold on **3 consecutive calendar days**. One odd week
   is not enough. After a retrain there is a **7-day cooldown**. A demo run is marked
   `simulated_drift: true` and never counts towards the streak. A forecast-error trigger
   (daylight MAE) is also built in, but it stays off until a production model sets the
   baseline.
7. **Promotion gate.** The trigger only starts training. The new model replaces
   `@production` only if its test daylight MAE is no worse than the current production
   model's. Otherwise the old model stays, and the reason is logged. The first
   `@production` model is chosen by a person
   (`python -m solarcast.models.promote --run-id <id> --first`).

## 3. Today's result

Real run on 2026-12-04, site `lahore_pvgis_01`:

- **Reference:** 12 Nov – 18 Dec in 2020, 2021 and 2022. 2664 rows, of which 1139 are
  daylight (1525 night rows left out).
- **Current:** 25 Nov 23:00 – 4 Dec 09:00 UTC. 203 rows, of which 88 are daylight; 9
  future hours dropped. 133 of the 336 window hours are missing, because the recent file
  had a gap before 25 Nov. *Fixed later the same day:* the daily run now looks back far
  enough to fill holes and keeps forecast hours out of the recent file. Re-run with a full
  window (20 Nov 11:00 – 4 Dec 10:00, 0 of 336 missing): again only wind drifted
  (1.091 vs 0.366), share 0.17, so the same decision.

| Column | Score | Threshold | Drifted |
|---|---|---|---|
| ghi_wm2 | 0.128 | 0.164 | no |
| gti_wm2 | 0.182 | 0.201 | no |
| temp_c | 0.237 | 0.530 | no |
| cloud_cover_pct | 0.500 | 0.727 | no |
| rel_humidity_pct | 0.480 | 0.896 | no |
| wind_speed_ms | 1.162 | 0.537 | **yes** |

Share = 1/6 = 0.17, which is not above 0.5, so **no drift and no retrain**. Wind really is
lower in 2024–2026 in Open-Meteo's archive. It is not a data mix-up, and retraining on
the same 2020–2023 data would not change it.

**Demo run** (`--demo-drift`, a smog-like shift: less sun, more cloud and humidity): 5 of 6
columns drifted, share 0.83 > 0.5, so **`RETRAIN TRIGGERED`**. The demo bypasses the
3-day streak by design and never counts towards a real one.

## 4. Output files (contract with the dashboard, keep keys stable)

All of these are under `reports/monitoring/`. They are also uploaded to the DagsHub
bucket's `monitoring/` when storage is configured.

| File | Keys |
|---|---|
| `latest.json` | `run_at`, `drift` (`sites.<site>.*`, `drift_detected`), `errors` (null until forecast logs exist), `decision` (`retrain`, `reasons`, `notes`), `training` (`status`: `not_triggered` / `dry_run` / `trained` / `pending_member2`; after training also `run_id`, `promoted`, `promotion`) |
| `history.jsonl` | one `latest.json` record per run (the streak rule reads it) |
| `drift_<site>_summary.json` | `reference`, `current`, `columns.<col>` (`score`, `threshold`, `drifted`), `calibration`, `decision` (`drifted`, `drift_share`, `threshold`, `rule`) |
| `drift_<site>.html` / `.json` | Evidently report (HTML for people, JSON raw result) |
| `drift_<site>_demo.*` | the same for `--demo-drift` runs |

## 5. Docker: runtime paths and environment (pipeline service)

### Paths the pipeline reads and writes

| Path in container | Direction | Needed for | Mounted today? |
|---|---|---|---|
| `/app/data/processed/hourly.parquet` | read | drift reference (from `dvc pull`) | yes (`./data`) |
| `/app/data/interim/recent/<site>.parquet` | read/write | daily ingestion writes, drift reads | yes (`./data`) |
| `/app/data/interim/history/`, `forecast_inputs/` | write | `/predict` history and tomorrow's weather | yes (`./data`) |
| `/app/data/interim/forecasts/<site>_<YYYY-MM-DD>.parquet` | read | forecast errors: **the API must write this** | the API service has no volume |
| `/app/reports/monitoring/` | write | monitoring output; the dashboard reads `./reports` read-only | yes (`./reports`) |
| `/app/models/`, `/app/dvc.lock` | write | retraining output and its DVC record | yes (`./models`, `./dvc.lock`) |
| `/app/.dvc/cache` | read/write | lets DVC check the mounted data and models against `dvc.lock` | yes (`./.dvc/cache`) |

### The pipeline image (fixed and tested on 2026-12-04)

The first version of the image couldn't run any flow: the package was installed into
site-packages, so every path pointed there, and it had none of the DVC files that retraining
needs. Now:
- `SOLARCAST_ROOT=/app` makes the code use the project folder;
- the image carries `dvc.yaml`, `dvc.lock`, `.dvc/config`, `.dvcignore` and
  `requirements-models.txt` (a training dependency), and DVC runs without git (`core.no_scm`);
- versions are pinned to the trained models' (torch 2.5.1, lightning 2.5.0, mlflow 2.22.5,
  …) and installed with `uv`;
- `docker/pipeline-entrypoint.sh` gives DVC the DagsHub token from `.env` at start-up (never
  stored in the image) and runs `dvc pull` if the dataset is missing.

Tested with the compose Prefect server: inside the container `dvc status` says "up to date";
daily ingestion completed; the drift check logged `RETRAIN TRIGGERED` for the demo
([evidence/docker_retrain_trigger_demo.log](evidence/docker_retrain_trigger_demo.log)) and
`RETRAIN NOT TRIGGERED` on real data
([evidence/docker_retrain_check_real.log](evidence/docker_retrain_check_real.log)).

```bash
docker compose --profile pipeline up --build        # Prefect server + the two daily schedules
docker compose --profile pipeline run --rm pipeline python -m solarcast.flows.retraining_flow --demo-drift --dry-run
```

### Still open

1. **Forecast log.** The API does not yet write
   `data/interim/forecasts/<site>_<date>.parquet` (columns `timestamp`, `p10_kwh`, `p50_kwh`,
   `p90_kwh`, `model_version`). It needs a volume the pipeline can read, for example
   `./data/interim/forecasts` mounted into both services.
2. **No `@production` model yet.** The API serves `MODEL_ALIAS=production`, so it has
   nothing to load until the first model is promoted by hand (Member 2/3's choice; in
   `eval.json` the baseline, MAE 0.4566, beats the TFT, MAE 0.4665).

### Environment variables (`env_file: .env`)

| Variable | Used by | Purpose |
|---|---|---|
| `DAGSHUB_REPO_OWNER`, `DAGSHUB_REPO` | storage, DVC | the shared DagsHub repo |
| `DAGSHUB_USER`, `DAGSHUB_TOKEN` | storage (uploads), DVC remote | the member's own credentials |
| `MLFLOW_TRACKING_URI`, `MLFLOW_TRACKING_USERNAME`, `MLFLOW_TRACKING_PASSWORD` | training, promotion gate, API | DagsHub MLflow |
| `MLFLOW_EXPERIMENT` | training | experiment name (default `solarcast`) |
| `MLFLOW_MODEL_NAME` | promotion gate, API | registered model (default `solarcast-tft`) |
| `MODEL_ALIAS` | API | which alias to serve (`production`) |
| `PREFECT_API_URL` | all flows | set in compose to `http://prefect:4200/api` |

Without `DAGSHUB_*`, monitoring still runs and keeps its files local only
(`storage not configured`).

**Question for Member 3:** what volume and log configuration do the API and pipeline
containers use? Point 1 above depends on it, and so does where the container logs (the
`RETRAIN TRIGGERED` lines) end up.
