"""Smoke test using the real saved TFT, when artifacts are available."""

import json

import numpy as np
import pandas as pd
import pytest

from solarcast.config import MODELS_DIR, ROOT


def test_real_tft_prediction():
    folder = MODELS_DIR / "tft"
    required = ["model.ckpt", "dataset_parameters.pt", "run.json"]

    if not all((folder / name).exists() for name in required):
        pytest.skip("Retrieve TFT artifacts to run the real-model smoke test.")

    pytest.importorskip("torch")
    pytest.importorskip("pytorch_forecasting")

    from solarcast.models.predict import load_model, predict

    request = json.loads(
        (ROOT / "tests/fixtures/history_request_lahore_pvgis_01.json")
        .read_text(encoding="utf-8")
    )
    model = load_model(folder)
    forecast = predict(
        model,
        request["history"],
        request["site"],
        request["forecast_date"],
    )

    assert len(forecast) == 24
    values = forecast[["p10_kwh", "p50_kwh", "p90_kwh"]].to_numpy()
    assert np.isfinite(values).all()
    assert (values >= 0).all()
    assert (values[:, 0] <= values[:, 1]).all()
    assert (values[:, 1] <= values[:, 2]).all()
    assert (values <= 1.1 * request["site"]["panel_capacity_kw"]).all()

    start = (
        pd.Timestamp(request["forecast_date"])
        .tz_localize("Asia/Karachi")
        .tz_convert("UTC")
    )
    expected = pd.date_range(start, periods=24, freq="h")
    assert pd.DatetimeIndex(forecast["timestamp"]).equals(expected)