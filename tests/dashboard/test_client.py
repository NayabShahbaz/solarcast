"""Dashboard helpers: the request it builds must be accepted by the real API, and report files
from Members 1 and 2 must be summarised without crashing when they are missing."""

import json
from datetime import UTC, datetime

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import solarcast.api.main as api
from solarcast.api.schemas import PredictRequest
from solarcast.dashboard import client

START = client.forecast_day_start(datetime(2026, 12, 4, 15, 0, tzinfo=UTC))


def test_forecast_starts_at_local_midnight():
    assert START.tz_convert(client.LOCAL_TZ).hour == 0
    assert START == pd.Timestamp("2026-12-04T19:00:00Z")  # midnight 5 Dec in Lahore (UTC+5)


def test_demo_history_is_168_contiguous_hours_ending_before_forecast():
    h = client.demo_history(10, START)
    assert len(h) == client.HISTORY_HOURS
    assert (h["timestamp"].diff().dropna() == pd.Timedelta(hours=1)).all()
    assert h["timestamp"].max() == START - pd.Timedelta(hours=1)
    assert h["generation_kwh"].between(0, 10).all()


@pytest.fixture
def api_client(monkeypatch, tmp_path):
    """The real API app with a stand-in model (same set-up as tests/api/test_api.py)."""
    def fake_predict(model, history, site, forecast_date):
        start = pd.Timestamp(forecast_date).tz_localize(client.LOCAL_TZ).tz_convert("UTC")
        return pd.DataFrame({"timestamp": pd.date_range(start, periods=24, freq="h"),
                             "p10_kwh": 0.1, "p50_kwh": 0.2, "p90_kwh": 0.3})

    monkeypatch.setattr(api, "predict", fake_predict)
    application = api.create_app(
        model_loader=lambda: {"model_version": "test-version", "run_id": "test-run"},
        forecast_dir=tmp_path / "forecasts",
        log_dir=tmp_path / "logs",
    )
    with TestClient(application) as c:
        yield c


def test_request_is_valid_for_the_api(api_client):
    body = client.build_request("lahore_pvgis_01", 10, client.demo_history(10, START))
    PredictRequest.model_validate(body)
    assert "future_weather" not in body
    assert body["forecast_date"] == "2026-12-05"
    r = api_client.post("/predict", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["model_version"] == "test-version"
    fc = client.forecast_frame(r.json())
    assert fc["local_time"].iloc[0].hour == 0
    assert len(fc) == 24
    assert str(fc["local_time"].dt.tz) == client.LOCAL_TZ


def test_upload_csv_and_full_request_json():
    h = client.demo_history(5, START)
    csv = h.to_csv(index=False).encode()
    assert len(client.parse_history_upload("h.csv", csv)) == 168
    req = json.dumps(client.build_request("x", 5, h)).encode()
    assert len(client.parse_history_upload("req.json", req)) == 168


def test_upload_rejects_short_or_incomplete_history():
    h = client.demo_history(5, START)
    with pytest.raises(ValueError, match="168"):
        client.parse_history_upload("h.csv", h.head(20).to_csv(index=False).encode())
    with pytest.raises(ValueError, match="ghi_wm2"):
        client.parse_history_upload("h.csv", h.drop(columns="ghi_wm2").to_csv(index=False).encode())


def test_site_capacity_uses_latest_capacity_history():
    site = {"panel_capacity_kw": None, "capacity_history": [
        {"from": "2025-06-16", "panel_capacity_kw": 3.69},
        {"from": "2025-08-11", "panel_capacity_kw": 6.05}]}
    assert client.site_capacity_kw(site) == 6.05
    assert client.site_capacity_kw({"panel_capacity_kw": 10.0}) == 10.0


def test_reports_are_optional_and_summarised():
    assert client.eval_table(None) is None
    assert client.monitoring_summary(None) is None
    table = client.eval_table({"tft": {"mae_kwh": 0.47, "rmse_kwh": 0.81}, "best": "tft"})
    assert list(table["model"]) == ["tft"]
    mon = client.monitoring_summary({
        "run_at": "2026-12-04T15:30:00+00:00",
        "drift": {"sites": {"lahore_pvgis_01": {"drift_share": 0.5,
                                                "drifted_columns": ["ghi_wm2"]}}},
        "decision": {"retrain": True, "reasons": ["drift 3 days"]},
        "training": {"status": "trained"},
    })
    assert mon["retrain"] is True
    assert mon["sites"]["lahore_pvgis_01"]["drifted_columns"] == ["ghi_wm2"]
