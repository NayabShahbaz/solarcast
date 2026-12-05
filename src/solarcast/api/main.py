"""SolarCast inference API with readiness checks and structured logs."""

import json
import logging
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from solarcast import __version__
from solarcast.api.schemas import (
    HourlyForecast,
    PredictRequest,
    PredictResponse,
)
from solarcast.config import INTERIM_DIR, ROOT, env
from solarcast.models.predict import load_model, predict


def save_forecast(forecast, site_id, forecast_date, model_version, folder):
    """Write atomically so monitoring never reads an incomplete file."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{site_id}_{forecast_date}.parquet"

    saved = forecast.copy()
    saved["model_version"] = model_version

    with NamedTemporaryFile(
        dir=folder, suffix=".parquet", delete=False
    ) as temporary:
        temporary_path = Path(temporary.name)

    try:
        saved.to_parquet(temporary_path, index=False)
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)

    return path


def create_app(model_loader=None, forecast_dir=None, log_dir=None):
    """Arguments allow tests to isolate model loading and output files."""
    forecast_dir = Path(
        forecast_dir
        or env("FORECAST_LOG_DIR", str(INTERIM_DIR / "forecasts"))
    )
    log_dir = Path(log_dir or env("API_LOG_DIR", str(ROOT / "logs")))

    @asynccontextmanager
    async def lifespan(app):
        log_dir.mkdir(parents=True, exist_ok=True)
        logger = logging.getLogger(f"solarcast.api.{id(app)}")
        logger.setLevel(logging.INFO)
        logger.propagate = False

        console = logging.StreamHandler()
        file_handler = logging.FileHandler(
            log_dir / "api.jsonl", encoding="utf-8"
        )
        for handler in (console, file_handler):
            handler.setFormatter(logging.Formatter("%(message)s"))
            logger.addHandler(handler)

        app.state.logger = logger
        app.state.model = None
        app.state.inference_lock = threading.Lock()

        try:
            model_uri = (
                env("MODEL_URI")
                or env("MODEL_ARTIFACT_DIR")
                or (
                    f"models:/{env('MLFLOW_MODEL_NAME', 'solarcast-tft')}"
                    f"@{env('MODEL_ALIAS', 'production')}"
                )
            )
            loader = model_loader or (
                lambda: load_model(model_uri)
            )
            app.state.model = loader()
            logger.info(json.dumps({
                "event": "model_loaded",
                "model_version": app.state.model["model_version"],
            }))
        except Exception as error:  # noqa: BLE001
            logger.error(json.dumps({
                "event": "model_load_failed",
                "error_category": type(error).__name__,
            }))

        try:
            yield
        finally:
            for handler in (console, file_handler):
                logger.removeHandler(handler)
                handler.close()

    app = FastAPI(
        title="SolarCast API",
        version=__version__,
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def log_request(request: Request, call_next):
        started = time.perf_counter()
        request_id = uuid.uuid4().hex
        request.state.error_category = None

        try:
            response = await call_next(request)
        except Exception as error:  # noqa: BLE001
            request.state.error_category = type(error).__name__
            response = JSONResponse(
                status_code=500,
                content={
                    "detail": "Internal service error.",
                    "request_id": request_id,
                },
            )

        if response.status_code >= 400 and request.state.error_category is None:
            request.state.error_category = (
                "validation_error"
                if response.status_code == 422
                else f"http_{response.status_code}"
            )

        model = getattr(app.state, "model", None)
        record = {
            "event": "http_request",
            "timestamp": datetime.now(timezone.utc).isoformat(),  # noqa: UP017
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": round(
                (time.perf_counter() - started) * 1000, 2
            ),
            "success": response.status_code < 400,
            "error_category": request.state.error_category,
            "model_version": (
                model["model_version"] if model is not None else None
            ),
        }
        app.state.logger.info(json.dumps(record))
        response.headers["X-Request-ID"] = request_id
        return response

    @app.get("/health")
    def health():
        model = app.state.model
        return JSONResponse(
            status_code=200 if model is not None else 503,
            content={
                "status": "ready" if model is not None else "not_ready",
                "model_version": (
                    model["model_version"] if model is not None else None
                ),
            },
        )

    @app.get("/model-info")
    def model_info():
        model = app.state.model
        if model is None:
            raise HTTPException(503, "Model is not loaded.")
        return {
            "model_name": "solarcast-tft",
            "model_version": model["model_version"],
            "run_id": model["run_id"],
            "history_hours": 168,
            "forecast_hours": 24,
        }

    @app.post("/predict", response_model=PredictResponse)
    def forecast(req: PredictRequest):
        model = app.state.model
        if model is None:
            raise HTTPException(503, "Model is not loaded.")

        try:
            with app.state.inference_lock:
                result = predict(
                    model,
                    [row.model_dump() for row in req.history],
                    req.site.model_dump(),
                    req.forecast_date,
                )
                forecasts = [
                    HourlyForecast(**row)
                    for row in result.to_dict(orient="records")
                ]
                save_forecast(
                    result,
                    req.site.site_id,
                    req.forecast_date,
                    model["model_version"],
                    forecast_dir,
                )
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

        provenance = dict(req.provenance or {})
        flags = [row.is_simulated for row in req.history]
        provenance["history_is_simulated"] = (
            True if all(flag is True for flag in flags)
            else False if all(flag is False for flag in flags)
            else None
        )

        return PredictResponse(
            site_id=req.site.site_id,
            model_version=model["model_version"],
            forecasts=forecasts,
            provenance=provenance,
        )

    return app


app = create_app()