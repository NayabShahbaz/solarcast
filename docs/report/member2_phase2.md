# Phase 2 model serving and API

The Phase 1 TFT is exposed through FastAPI. At startup, the service resolves
the production alias in the remote DagsHub MLflow registry and retrieves
the selected checkpoint and fitted preprocessing. The documented serving
version is solarcast-tft version 2. The model is loaded once on CPU;
no retraining or preprocessing refitting occurs during requests.

POST /predict accepts site details, a forecast date and 168 contiguous
hours of generation/weather history. Future calendar features are built
internally. The service returns 24 UTC hourly p10/p50/p90 forecasts in kWh,
the model version and provenance. The current checkpoint supports the
reference site lahore_pvgis_01. The supplied history example is simulated.

GET /health reports readiness and returns HTTP 503 if model loading failed.
GET /model-info identifies the served model. Invalid requests are rejected
with HTTP 422. Request logs record status, latency, request ID, model
version and error category. Forecasts are saved atomically to parquet files
for the separate forecast-error monitoring pipeline.

Local verification passed 27 API, real-checkpoint smoke and promotion tests.
A real HTTP request returned 24 forecasts from registry version 2, and an
invalid-capacity request returned HTTP 422. Example logged request durations
were 174.72 ms for a successful prediction and 3.78 ms for a rejected request;
these individual observations are not a performance benchmark.

Evidence:
- api_health_local.png
- api_prediction_local.png
- api_service_logs_local.png
- mlflow_registry_production.png

These screenshots demonstrate local serving and the remote registry.
Container/cloud deployment evidence and full-repository CI verification
must be supplied separately.