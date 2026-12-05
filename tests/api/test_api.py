"""API validation, readiness, forecast output and service-log tests."""

import copy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import solarcast.api.main as api

# 23:00 Lahore (UTC+5) on 4 Dec 2026 = 18:00 UTC -> forecast day is 5 Dec, starting 19:00 UTC
LAST_HOUR = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)

@pytest.fixture
def body():
    path = (
        Path(__file__).resolve().parents[1]
        / "fixtures/history_request_lahore_pvgis_01.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def client(monkeypatch, tmp_path):
    def fake_predict(model, history, site, forecast_date):
        start = (
            pd.Timestamp(forecast_date)
            .tz_localize("Asia/Karachi")
            .tz_convert("UTC")
        )
        return pd.DataFrame({
            "timestamp": pd.date_range(start, periods=24, freq="h"),
            "p10_kwh": np.full(24, 0.1),
            "p50_kwh": np.full(24, 0.2),
            "p90_kwh": np.full(24, 0.3),
        })

    monkeypatch.setattr(api, "predict", fake_predict)
    application = api.create_app(
        model_loader=lambda: {
            "model_version": "test-version",
            "run_id": "test-run",
        },
        forecast_dir=tmp_path / "forecasts",
        log_dir=tmp_path / "logs",
    )
    with TestClient(application) as test_client:
        yield test_client


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_model_info(client):
    response = client.get("/model-info")
    assert response.status_code == 200
    assert response.json()["model_version"] == "test-version"


def test_predict_returns_expected_day(client, body):
    response = client.post("/predict", json=body)
    assert response.status_code == 200
    result = response.json()

    assert result["model_version"] == "test-version"
    assert len(result["forecasts"]) == 24
    assert result["provenance"]["history_is_simulated"] is True

    expected = pd.date_range(
        pd.Timestamp(body["forecast_date"])
        .tz_localize("Asia/Karachi")
        .tz_convert("UTC"),
        periods=24,
        freq="h",
    )
    actual = pd.to_datetime(
        [row["timestamp"] for row in result["forecasts"]],
        utc=True,
    )
    assert actual.equals(expected)

    for row in result["forecasts"]:
        assert 0 <= row["p10_kwh"] <= row["p50_kwh"] <= row["p90_kwh"]

    assert response.headers["X-Request-ID"]


@pytest.mark.parametrize(
    "problem",
    ["short", "duplicate", "capacity", "missing_value", "range", "timezone"],
)
def test_invalid_requests(client, body, problem):
    request = copy.deepcopy(body)

    if problem == "short":
        request["history"].pop()
    elif problem == "duplicate":
        request["history"][1]["timestamp"] = (
            request["history"][0]["timestamp"]
        )
    elif problem == "capacity":
        request["site"]["panel_capacity_kw"] = 0
    elif problem == "missing_value":
        request["history"][0]["temp_c"] = None
    elif problem == "range":
        request["history"][0]["cloud_cover_pct"] = 101
    elif problem == "timezone":
        request["history"][0]["timestamp"] = (
            request["history"][0]["timestamp"].replace("Z", "")
        )

    assert client.post("/predict", json=request).status_code == 422


def test_forecast_file(client, body, tmp_path):
    assert client.post("/predict", json=body).status_code == 200

    path = (
        tmp_path / "forecasts"
        / f"{body['site']['site_id']}_{body['forecast_date']}.parquet"
    )
    saved = pd.read_parquet(path)

    assert len(saved) == 24
    assert saved.columns.tolist() == [
        "timestamp", "p10_kwh", "p50_kwh", "p90_kwh", "model_version",
    ]
    assert saved["model_version"].eq("test-version").all()


def test_structured_logs(client, body, tmp_path):
    client.post("/predict", json=body)
    body["site"]["panel_capacity_kw"] = 0
    client.post("/predict", json=body)

    records = [
        json.loads(line)
        for line in (tmp_path / "logs/api.jsonl")
        .read_text(encoding="utf-8").splitlines()
    ]
    requests = [
        row for row in records if row["event"] == "http_request"
    ]

    assert [row["status_code"] for row in requests] == [200, 422]
    assert requests[1]["error_category"] == "validation_error"
    assert all(row["duration_ms"] >= 0 for row in requests)
    assert all(row["request_id"] for row in requests)


def test_model_load_failure(body, tmp_path):
    def fail_loading():
        raise FileNotFoundError("Model unavailable")

    application = api.create_app(
        model_loader=fail_loading,
        forecast_dir=tmp_path / "forecasts",
        log_dir=tmp_path / "logs",
    )
    with TestClient(application) as client:
        assert client.get("/health").status_code == 503
        assert client.get("/model-info").status_code == 503
        assert client.post("/predict", json=body).status_code == 503


def test_inference_failure(client, body, monkeypatch):
    def fail_prediction(*args):
        raise RuntimeError("Internal inference failure")

    monkeypatch.setattr(api, "predict", fail_prediction)
    response = client.post("/predict", json=body)

    assert response.status_code == 500
    assert response.json()["detail"] == "Internal service error."