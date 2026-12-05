"""API contract (D2): request = site + 168 consecutive hours ending 23:00 Lahore time with all
model inputs; response = 24 hourly forecasts from local midnight + model version + simulated flag."""

from datetime import UTC, datetime, timedelta

import pandas as pd
from fastapi.testclient import TestClient

from solarcast.api.main import app

client = TestClient(app)

# 23:00 Lahore (UTC+5) on 4 Dec 2026 = 18:00 UTC -> forecast day is 5 Dec, starting 19:00 UTC
LAST_HOUR = datetime(2026, 12, 4, 18, 0, tzinfo=UTC)


def _row(t: datetime) -> dict:
    return {"timestamp": t.isoformat(), "generation_kwh": 1.0, "ghi_wm2": 300.0, "gti_wm2": 350.0,
            "temp_c": 20.0, "cloud_cover_pct": 10.0, "rel_humidity_pct": 50.0,
            "wind_speed_ms": 2.0}


def _body(n: int = 168, last: datetime = LAST_HOUR, site_id: str = "lahore_pvgis_01",
          capacity: float = 10) -> dict:
    rows = [_row(last - timedelta(hours=n - 1 - i)) for i in range(n)]
    return {"site": {"site_id": site_id, "panel_capacity_kw": capacity}, "history": rows}


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_predict_returns_24_hours_from_local_midnight():
    r = client.post("/predict", json=_body())
    assert r.status_code == 200, r.text
    out = r.json()
    ts = pd.to_datetime([f["timestamp"] for f in out["forecasts"]], utc=True)
    assert len(ts) == 24
    assert ts[0] == pd.Timestamp("2026-12-04T19:00:00Z")
    assert ts[0].tz_convert("Asia/Karachi").hour == 0
    assert (ts[1:] - ts[:-1] == pd.Timedelta(hours=1)).all()
    assert "model_version" in out


def test_simulated_flag_comes_from_site_config():
    assert client.post("/predict", json=_body()).json()["simulated"] is True        # PVGIS site
    home = _body(site_id="lahore_home_01")
    assert client.post("/predict", json=home).json()["simulated"] is False          # real inverter
    unknown = _body(site_id="someone_else")
    assert client.post("/predict", json=unknown).json()["simulated"] is True        # unknown -> safe


def test_future_weather_is_no_longer_needed_and_ignored_if_sent():
    body = _body()
    body["future_weather"] = [{"timestamp": "2026-12-05T00:00:00Z"}]
    assert client.post("/predict", json=body).status_code == 200


def test_rejects_short_history():
    assert client.post("/predict", json=_body(n=10)).status_code == 422


def test_rejects_gap_in_history():
    body = _body()
    del body["history"][100]
    body["history"].insert(0, _row(LAST_HOUR - timedelta(hours=168)))
    r = client.post("/predict", json=body)
    assert r.status_code == 422
    assert "consecutive" in r.text


def test_rejects_history_not_ending_at_local_midnight():
    r = client.post("/predict", json=_body(last=LAST_HOUR + timedelta(hours=3)))
    assert r.status_code == 422
    assert "23:00 Lahore" in r.text


def test_rejects_missing_model_input():
    body = _body()
    del body["history"][5]["gti_wm2"]
    assert client.post("/predict", json=body).status_code == 422
    body = _body()
    body["history"][7]["generation_kwh"] = None
    assert client.post("/predict", json=body).status_code == 422


def test_rejects_invalid_capacity_and_impossible_generation():
    assert client.post("/predict", json=_body(capacity=-5)).status_code == 422
    body = _body(capacity=10)
    body["history"][3]["generation_kwh"] = 50.0  # > 1.1 x 10 kW in one hour
    assert client.post("/predict", json=body).status_code == 422


def test_rejects_naive_timestamps():
    body = _body()
    for r in body["history"]:
        r["timestamp"] = r["timestamp"].replace("+00:00", "")
    assert client.post("/predict", json=body).status_code == 422
