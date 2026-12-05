# Model serving workflow

## What is implemented

- Real TFT inference on CPU using saved preprocessing.
- Production model resolution through DagsHub MLflow.
- POST /predict, GET /health and GET /model-info.
- Input validation, structured request logs and forecast parquet files.
- API tests, model-load failure tests and a real-checkpoint smoke test.

## Install and run

Use the project virtual environment. Install the serving dependencies and
the project itself:

```powershell
python -m pip install -r requirements-serving.txt
python -m pip install -e .
python -m uvicorn solarcast.api.main:app --host 0.0.0.0 --port 8000
```

These commands assume the virtual environment is active/on PATH.
The serving versions were tested on Windows Python 3.10.
Member 3 must verify installation in the Linux container.

## Model loading

The API loads the model once at startup. Source selection order:

1. MODEL_URI, if provided.
2. MODEL_ARTIFACT_DIR, if provided.
3. models:/<MLFLOW_MODEL_NAME>@<MODEL_ALIAS>.

Defaults: MLFLOW_MODEL_NAME=solarcast-tft, MODEL_ALIAS=production.

Registry loading resolves the alias and downloads checkpoint/model.ckpt
and checkpoint/dataset_parameters.pt from the selected version's run.
Downloads are stored under models/serving/<version>/<run_id>/.

At the documented test, production resolved to version 2:
run 01505375cdb648d7ba27943b8678008f.

The running process keeps that version until restarted. Moving the
registry alias alone does not reload an already running API.

For explicit local loading, set MODEL_ARTIFACT_DIR to a directory
containing model.ckpt, dataset_parameters.pt and run.json.

A loading failure leaves /health returning HTTP 503 and prevents prediction.
No placeholder forecast or silent fallback is served.

## Environment and container settings

Keep personal credentials in .env or cloud secrets, never in the image.

Required for registry loading:
- MLFLOW_TRACKING_URI
- MLFLOW_TRACKING_USERNAME
- MLFLOW_TRACKING_PASSWORD

Artifact selection:
- MLFLOW_MODEL_NAME=solarcast-tft
- MODEL_ALIAS=production
- MODEL_URI: optional explicit models:/NAME@ALIAS
- MODEL_ARTIFACT_DIR: optional explicit local artifact directory

Runtime:
- SOLARCAST_ROOT=/app for a non-editable container installation
- FORECAST_LOG_DIR=/app/data/interim/forecasts
- API_LOG_DIR=/app/logs

The API needs write access to its artifact download directory, forecast
directory and log directory. Registry downloads require outbound access
and credentials during startup.

## Request and response

Example request:
tests/fixtures/history_request_lahore_pvgis_01.json

Fields:
- site: site_id and positive panel_capacity_kw
- forecast_date: YYYY-MM-DD, interpreted in Asia/Karachi
- history: exactly 168 contiguous hourly records before forecast midnight
- provenance: optional metadata

No future_weather field is accepted.

Required history values:
timestamp, generation_kwh, ghi_wm2, gti_wm2, temp_c,
cloud_cover_pct, rel_humidity_pct, wind_speed_ms.

The saved model currently supports site_id lahore_pvgis_01.
Unknown site IDs are rejected rather than silently mapped.

Response:
site_id, model_version, 24 hourly forecasts and provenance.
Each forecast contains timestamp, p10_kwh, p50_kwh and p90_kwh.
Timestamps are UTC; the forecast starts at Lahore midnight.

History in the supplied fixture is simulated, not measured household data.
The fixture is a dated replay example, not automatically refreshed live data.

## Monitoring integration

Forecast files:
data/interim/forecasts/<site_id>_<forecast_date>.parquet

Columns:
timestamp, p10_kwh, p50_kwh, p90_kwh, model_version.

Writes are atomic. A later successful request for the same site/day replaces
that file. Member 1's monitoring reads these files once actuals are available.

Member 3 must mount the same forecast directory into the API and pipeline
containers. Persist /app/logs and, optionally, the downloaded artifact cache.

Service logs:
- JSON records on stdout, available through container/cloud logs.
- The same records in logs/api.jsonl.

Request records include request ID, UTC timestamp, route, HTTP status,
duration_ms, success, error category and model version.
The duration covers request handling, not only model inference.

## Verification

27 API, real-model smoke and promotion tests passed locally.
The full repository suite was not run successfully in this Python 3.10
environment: other components require additional dependencies and use
Python 3.11 features. Run the complete suite in the configured CI environment.

Local HTTP checks passed:
- /health: 200, ready, version 2
- /model-info: 200
- valid /predict: 200, 24 forecasts
- invalid capacity: 422
- forecast parquet and structured request logs created

## Member 3 handover

- Use requirements-serving.txt for API dependency pins.
- Install the project package in the image.
- Configure secrets and the runtime paths above.
- Call the actual API from the dashboard.
- Verify the container stack and live deployed endpoints.
- Capture cloud/container evidence separately from the local screenshots.