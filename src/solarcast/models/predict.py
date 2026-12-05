"""CPU inference using the saved TFT and fitted preprocessing."""

import json
from pathlib import Path

import numpy as np
import pandas as pd

from solarcast.config import MODELS_DIR, env


def download_registry_model(model_uri):
    """Resolve a registry alias and download its inference artifacts."""
    import mlflow
    from mlflow.tracking import MlflowClient

    tracking_uri = env("MLFLOW_TRACKING_URI")
    if not tracking_uri:
        raise ValueError("MLFLOW_TRACKING_URI is not configured.")

    reference = model_uri.removeprefix("models:/")
    if "@" not in reference:
        raise ValueError("Use models:/MODEL_NAME@ALIAS.")

    name, alias = reference.rsplit("@", 1)
    mlflow.set_tracking_uri(tracking_uri)
    client = MlflowClient(
        tracking_uri=tracking_uri,
        registry_uri=tracking_uri,
    )
    version = client.get_model_version_by_alias(name, alias)

    # Keep each resolved model version/run in a separate directory.
    cache = (
        MODELS_DIR / "serving"
        / str(version.version) / version.run_id
    )
    cache.mkdir(parents=True, exist_ok=True)

    checkpoint = Path(client.download_artifacts(
        version.run_id,
        "checkpoint/model.ckpt",
        dst_path=str(cache),
    ))
    parameters = Path(client.download_artifacts(
        version.run_id,
        "checkpoint/dataset_parameters.pt",
        dst_path=str(cache),
    ))

    if checkpoint.parent != parameters.parent:
        raise RuntimeError("Model artifacts downloaded to different folders.")

    metadata = {
        "run_id": version.run_id,
        "registered_model": name,
        "registered_version": str(version.version),
        "model_uri": model_uri,
    }
    folder = checkpoint.parent
    (folder / "run.json").write_text(
        json.dumps(metadata, indent=2),
        encoding="utf-8",
    )
    return folder

def load_model(model_uri=None):
    """Load a local artifact directory once, normally at API startup."""
    import torch
    from pytorch_forecasting import TemporalFusionTransformer

    if model_uri and str(model_uri).startswith("models:/"):
        folder = download_registry_model(str(model_uri))
    else:
        folder = Path(model_uri) if model_uri else MODELS_DIR / "tft"

    required = ["model.ckpt", "dataset_parameters.pt", "run.json"]
    for name in required:
        if not (folder / name).is_file():
            raise FileNotFoundError(f"Missing model artifact: {folder / name}")

    metadata = json.loads(
        (folder / "run.json").read_text(encoding="utf-8")
    )
    torch.set_num_threads(4)

    parameters = torch.load(
        folder / "dataset_parameters.pt",
        map_location="cpu",
        weights_only=False,
    )
    network = TemporalFusionTransformer.load_from_checkpoint(
        str(folder / "model.ckpt"),
        map_location="cpu",
    )
    network.cpu()
    network.eval()

    return {
        "network": network,
        "parameters": parameters,
        "model_version": str(metadata["registered_version"]),
        "run_id": metadata["run_id"],
    }


def predict(model, history, site, forecast_date):
    """Return 24 hourly p10/p50/p90 forecasts in kWh."""
    import torch
    from pytorch_forecasting import TimeSeriesDataSet

    from solarcast.models.tft import PAST_WEATHER, prepare_frame

    capacity = float(site["panel_capacity_kw"])
    if not np.isfinite(capacity) or capacity <= 0:
        raise ValueError("Panel capacity must be finite and positive.")

    site_id = str(site["site_id"])
    parameters = model["parameters"]
    categories = parameters["categorical_encoders"]["site_id"].classes_
    if site_id not in categories:
        raise ValueError(
            f"Unsupported site_id. Supported sites: {list(categories)}"
        )

    history = pd.DataFrame(history).copy()
    required = ["timestamp", "generation_kwh"] + PAST_WEATHER
    missing = set(required) - set(history.columns)
    if missing:
        raise ValueError(f"Missing history fields: {sorted(missing)}")

    if len(history) != 168:
        raise ValueError("Exactly 168 hourly history records are required.")

    # Reject timestamps without an explicit timezone.
    if any(pd.Timestamp(value).tzinfo is None for value in history["timestamp"]):
        raise ValueError("History timestamps must include a timezone.")

    history["timestamp"] = pd.to_datetime(
        history["timestamp"], utc=True
    )
    history = history.sort_values("timestamp").reset_index(drop=True)

    day = pd.Timestamp(forecast_date)
    if day.tzinfo is not None or day != day.normalize():
        raise ValueError("forecast_date must be a date in YYYY-MM-DD format.")

    start = day.tz_localize("Asia/Karachi").tz_convert("UTC")
    expected_history = pd.date_range(
        start=start - pd.Timedelta(hours=168),
        periods=168,
        freq="h",
    )
    if not pd.DatetimeIndex(history["timestamp"]).equals(expected_history):
        raise ValueError(
            "History must contain the 168 contiguous hours immediately "
            "before midnight Lahore time on forecast_date."
        )

    numeric = ["generation_kwh"] + PAST_WEATHER
    history[numeric] = history[numeric].apply(
        pd.to_numeric, errors="raise"
    )
    if not np.isfinite(history[numeric].to_numpy(dtype=float)).all():
        raise ValueError("History contains missing or non-finite values.")

    if (
        (history["generation_kwh"] < 0)
        | (history["generation_kwh"] > 1.1 * capacity)
    ).any():
        raise ValueError("Historical generation is outside capacity bounds.")

    history = history[required].copy()
    history["site_id"] = site_id
    history["panel_capacity_kw"] = capacity

    future_times = pd.date_range(start=start, periods=24, freq="h")
    future = pd.DataFrame({
        "timestamp": future_times,
        "site_id": site_id,
        "panel_capacity_kw": capacity,
        "generation_kwh": 0.0,
    })
    for column in PAST_WEATHER:
        future[column] = 0.0

    # Future unknown fields are placeholders required by the dataset.
    # TFT uses only known calendar features in the forecast period.
    frame = prepare_frame(
        pd.concat([history, future], ignore_index=True)
    )
    dataset = TimeSeriesDataSet.from_parameters(
        parameters,
        frame,
        predict=True,
        stop_randomization=True,
        min_prediction_idx=int(start.value // 3_600_000_000_000),
    )
    if len(dataset) != 1:
        raise ValueError("Expected exactly one forecasting window.")

    loader = dataset.to_dataloader(
        train=False, batch_size=1, num_workers=0
    )
    x, _ = next(iter(loader))

    network = model["network"]
    with torch.inference_mode():
        values = network(x)["prediction"][0].cpu().numpy()

    quantiles = list(network.loss.quantiles)
    positions = [quantiles.index(q) for q in (0.1, 0.5, 0.9)]
    values = values[:, positions]

    if values.shape != (24, 3) or not np.isfinite(values).all():
        raise RuntimeError("Model returned invalid forecasts.")

    # Match Phase 1 evaluation: order quantiles and clip per-kW values.
    values = np.clip(np.sort(values, axis=1), 0, 1.1) * capacity

    return pd.DataFrame({
        "timestamp": future_times,
        "p10_kwh": values[:, 0],
        "p50_kwh": values[:, 1],
        "p90_kwh": values[:, 2],
    })