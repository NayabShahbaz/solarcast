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


def _forecast(start=START):
    """24 local hours with a midday bell: 1 kWh at 9-15 Lahore, peak 3 kWh at 12, zero at night."""
    ts = pd.date_range(start, periods=24, freq="h")
    local = ts.tz_convert(client.LOCAL_TZ).hour
    p50 = [3.0 if h == 12 else 1.0 if 9 <= h <= 15 else 0.0 for h in local]
    return client.forecast_frame({"forecasts": [
        {"timestamp": t.isoformat(), "p10_kwh": v * 0.5, "p50_kwh": v, "p90_kwh": v * 1.5}
        for t, v in zip(ts, p50, strict=True)]})


def test_hour_labels_use_a_12_hour_clock():
    at = pd.Timestamp("2026-12-05 00:00", tz=client.LOCAL_TZ)
    labels = [client.hour_label(at + pd.Timedelta(hours=h)) for h in (0, 6, 11, 12, 15, 23)]
    assert labels == ["12 am", "6 am", "11 am", "12 pm", "3 pm", "11 pm"]


def test_day_summary_in_plain_numbers():
    s = client.day_summary(_forecast())
    assert s["day"] == "Saturday 05 December 2026"
    assert s["total_kwh"] == 9.0 and s["low_kwh"] == 4.5 and s["high_kwh"] == 13.5
    assert s["peak_hour"] == "12 pm" and s["peak_kwh"] == 3.0
    assert s["window"] == ("9 am", "4 pm")  # last productive hour is 3-4 pm


def test_hourly_table_has_plain_columns():
    table = client.hourly_table(_forecast())
    assert list(table.columns) == ["Hour", "Expected (kWh)", "Low estimate (kWh)",
                                   "High estimate (kWh)"]
    assert len(table) == 24 and table["Hour"].iloc[0] == "12 am"


def test_accuracy_summary_uses_friendly_names():
    assert client.accuracy_summary(None) is None
    acc = client.accuracy_summary({"baselines": {"mae_kwh": 0.4566}, "tft": {"mae_kwh": 0.4665},
                                   "best": "baselines"})
    assert acc["served"] == "SolarCast forecast model"
    assert acc["better"] == "Simple comparison method"
    assert acc["errors"]["SolarCast forecast model"] == pytest.approx(0.4665)


def test_website_loads_when_the_service_is_down(monkeypatch):
    """The whole page renders (no crash) and explains the outage in plain words."""
    pytest.importorskip("streamlit")
    pytest.importorskip("plotly")
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("API_URL", "http://127.0.0.1:9")  # nothing listens here
    monkeypatch.setattr(client, "fetch_shared_monitoring", lambda: None)  # no network in tests
    at = AppTest.from_file("../../src/solarcast/dashboard/app.py", default_timeout=30).run()
    assert not at.exception
    assert any("isn't available" in w.value for w in at.warning)
    assert at.button[-1].disabled  # can't ask for a forecast while the service is down


def test_website_shows_accuracy_and_data_check_in_plain_words(monkeypatch, tmp_path):
    pytest.importorskip("streamlit")
    pytest.importorskip("plotly")
    from streamlit.testing.v1 import AppTest

    (tmp_path / "monitoring").mkdir()
    (tmp_path / "eval.json").write_text(json.dumps(
        {"baselines": {"mae_kwh": 0.4566}, "tft": {"mae_kwh": 0.4665}}))
    (tmp_path / "monitoring" / "latest.json").write_text(json.dumps({
        "run_at": "2026-12-04T15:30:00+00:00",
        "drift": {"sites": {"lahore_pvgis_01": {
            "drift_share": 0.67, "drifted_columns": ["ghi_wm2", "cloud_cover_pct"],
            "decision": {"drifted": True}}}},
        "decision": {"retrain": True, "reasons": ["drift 3 days"]},
        "training": {"status": "dry_run"}}))
    monkeypatch.setattr(client, "fetch_shared_monitoring", lambda: None)  # no network in tests
    monkeypatch.setenv("API_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path))
    at = AppTest.from_file("../../src/solarcast/dashboard/app.py", default_timeout=30).run()
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    assert "Simple comparison method" in text or any(
        "Simple comparison method" in str(d.value) for d in at.dataframe)
    assert "changed unusually?** Yes" in text
    assert "cloud cover and sunshine changed" in text
    assert "an update was requested" in text


def test_one_moved_input_is_not_called_drift():
    """Member 1's rule: a site drifts only when more than half of its inputs drift."""
    mon = client.monitoring_summary({
        "run_at": "2026-12-04T11:31:45+00:00",
        "drift": {"sites": {"lahore_pvgis_01": {
            "drift_share": 0.167, "drifted_columns": ["wind_speed_ms"],
            "decision": {"drifted": False, "drift_share": 0.167, "threshold": 0.5}}}},
        "decision": {"retrain": False}})
    site = mon["sites"]["lahore_pvgis_01"]
    assert site["drifted"] is False and site["drifted_columns"] == ["wind_speed_ms"]
    assert client.changed_inputs_text(mon) == "wind speed"
    # older files without a per-site decision fall back to the same 0.5 share rule
    old = client.monitoring_summary({"drift": {"sites": {"a": {"drift_share": 0.5},
                                                         "b": {"drift_share": 0.83}}}})
    assert old["sites"]["a"]["drifted"] is False and old["sites"]["b"]["drifted"] is True


def test_newest_report_prefers_the_latest_check():
    old, new = {"run_at": "2026-12-01T10:00:00+00:00"}, {"run_at": "2026-12-04T10:00:00+00:00"}
    assert client.newest_report(old, new) is new
    assert client.newest_report(None, old) is old
    assert client.newest_report(None, None) is None


def test_shared_data_check_is_skipped_without_dagshub_settings(monkeypatch):
    from solarcast.data import storage

    monkeypatch.setattr(storage, "is_configured", lambda: False)
    assert client.fetch_shared_monitoring() is None


def test_shared_data_check_survives_storage_errors(monkeypatch):
    from solarcast.data import storage

    def broken():
        raise RuntimeError("no network")

    monkeypatch.setattr(storage, "is_configured", lambda: True)
    monkeypatch.setattr(storage, "client", broken)
    assert client.fetch_shared_monitoring() is None


# ---------------------------------------------------------------- latest Lahore weather (live)
SITE = {"site_id": "lahore_pvgis_01", "latitude": 31.52, "longitude": 74.36,
        "panel_capacity_kw": 10.0, "tilt_deg": 20, "azimuth_deg": 180}
NOW = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)  # forecast day 5 Dec, starts 19:00 UTC 4 Dec


def fake_open_meteo(drop_hour=None):
    """What the Open-Meteo call returns: hourly weather, 8 past days + 2 forecast days."""
    def fetch(site, attempts=2):
        idx = pd.date_range("2026-11-26T00:00Z", "2026-12-05T23:00Z", freq="h")
        local = idx.tz_convert(client.LOCAL_TZ).hour
        sun = [max(0.0, __import__("math").sin(__import__("math").pi * (h - 6) / 12))
               for h in local]
        df = pd.DataFrame({"timestamp": idx, "ghi_wm2": [700 * s for s in sun],
                           "gti_wm2": [800 * s for s in sun], "temp_c": 20.0,
                           "cloud_cover_pct": 10.0, "rel_humidity_pct": 50.0,
                           "wind_speed_ms": 2.0})
        if drop_hour is not None:  # a long hole the cleaning step can't fill
            df = df[(df["timestamp"] < drop_hour) |
                    (df["timestamp"] >= drop_hour + pd.Timedelta(hours=12))]
        return df
    return fetch


def test_live_week_is_real_weather_with_estimated_output(monkeypatch):
    monkeypatch.setattr(client, "fetch_live_weather", fake_open_meteo())
    small, info = client.live_history(SITE, 5.0, now=NOW)
    big, _ = client.live_history(SITE, 10.0, now=NOW)
    assert list(small.columns) == client.HISTORY_COLUMNS
    assert len(small) == client.HISTORY_HOURS
    assert small["timestamp"].max() == START - pd.Timedelta(hours=1)  # 23:00 Lahore tonight
    assert (small["timestamp"].diff().dropna() == pd.Timedelta(hours=1)).all()
    # estimated output scales with the visitor's system size; nothing at night
    assert big["generation_kwh"].sum() == pytest.approx(2 * small["generation_kwh"].sum())
    assert small["generation_kwh"].max() > 0 and small["generation_kwh"].min() == 0
    assert info["forecast_hours"] == 4  # 15:00-18:00 UTC haven't happened yet
    body = client.build_request("lahore_pvgis_01", 5.0, small)
    assert body["forecast_date"] == "2026-12-05"
    PredictRequest(**body)


def test_live_week_with_gaps_or_no_service_is_refused_politely(monkeypatch):
    import requests
    monkeypatch.setattr(client, "fetch_live_weather",
                        fake_open_meteo(drop_hour=pd.Timestamp("2026-12-02T06:00Z")))
    with pytest.raises(ValueError, match="gaps"):
        client.live_history(SITE, 5.0, now=NOW)

    monkeypatch.undo()
    calls = []

    def hangs(url, params=None, timeout=None, headers=None):
        calls.append(timeout)
        raise requests.Timeout("read timed out")
    monkeypatch.setattr(client.requests, "get", hangs)
    with pytest.raises(ValueError, match="weather service"):
        client.live_history(SITE, 5.0, now=NOW)
    assert calls == [(5, 20), (5, 20)]  # short timeout, one retry: a visitor is waiting


def test_website_forecasts_from_the_latest_weather_by_default(monkeypatch, api_client):
    pytest.importorskip("streamlit")
    pytest.importorskip("plotly")
    from streamlit.testing.v1 import AppTest

    week = client.demo_history(5, START)
    info = {"from": week["timestamp"].min(), "to": week["timestamp"].max(), "forecast_hours": 4}
    sent = []

    def predict(api_url, body, timeout=60):
        sent.append(body)
        r = api_client.post("/predict", json=body)
        assert r.status_code == 200, r.text
        return r.json()

    monkeypatch.setattr(client, "fetch_shared_monitoring", lambda: None)
    monkeypatch.setattr(client, "api_get", lambda *a, **k: {"model_version": "2"})
    monkeypatch.setattr(client, "live_week", lambda site, cap, now=None: (week, info))
    monkeypatch.setattr(client, "api_predict", predict)
    at = AppTest.from_file("../../src/solarcast/dashboard/app.py", default_timeout=30).run()
    assert at.radio[0].value.startswith("Use the latest Lahore weather")
    at.button[-1].click().run()
    assert not at.exception
    assert sent and sent[0]["site"]["site_id"] == "lahore_pvgis_01"
    text = " ".join(c.value for c in at.caption)
    assert "real Lahore weather" in text and "estimated" in text


def test_hourly_snapshot_is_stored_and_scaled_to_the_visitors_system(monkeypatch):
    """The GitHub job stores a 1 kW week; the website scales it (no Open-Meteo call on Render)."""
    from solarcast.data import storage

    store = {}

    class FakeBucket:
        def put_object(self, Bucket, Key, Body, ContentType):
            store[Key] = Body

        def get_object(self, Bucket, Key):
            import io
            return {"Body": io.BytesIO(store[Key])}

    monkeypatch.setattr(storage, "is_configured", lambda: True)
    monkeypatch.setattr(storage, "client", lambda: FakeBucket())
    monkeypatch.setattr(storage, "bucket", lambda: "solarcast")
    monkeypatch.setattr(client, "fetch_live_weather", fake_open_meteo())
    assert client.publish_live_snapshot(SITE, now=NOW) == "live/lahore_pvgis_01_week.json"

    direct, _ = client.live_history(SITE, 6.0, now=NOW)

    def blocked(site, attempts=2):
        raise AssertionError("must not call Open-Meteo when the snapshot is current")
    monkeypatch.setattr(client, "fetch_live_weather", blocked)
    week, info = client.live_week(SITE, 6.0, now=NOW)
    assert len(week) == client.HISTORY_HOURS
    assert week["generation_kwh"].sum() == pytest.approx(direct["generation_kwh"].sum())
    assert info["fetched_at"] == pd.Timestamp(NOW)
    assert info["forecast_hours"] == 4


def test_yesterdays_snapshot_is_not_used(monkeypatch):
    monkeypatch.setattr(client, "fetch_live_weather", fake_open_meteo())
    snap = client.live_snapshot(SITE, now=NOW)
    next_day = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)
    assert client.snapshot_week(snap, 5.0, now=NOW) is not None
    assert client.snapshot_week(snap, 5.0, now=next_day) is None
    assert client.snapshot_week(None, 5.0, now=NOW) is None
    # a current snapshot is used; yesterday's one -> the website fetches the weather itself
    monkeypatch.setattr(client, "fetch_shared_live_week", lambda site_id: snap)
    assert "fetched_at" in client.live_week(SITE, 5.0, now=NOW)[1]
    later = datetime(2026, 12, 4, 20, 0, tzinfo=UTC)  # after Lahore midnight: next forecast day
    week, info = client.live_week(SITE, 5.0, now=later)
    assert "fetched_at" not in info
    assert week["timestamp"].max() == pd.Timestamp("2026-12-05T18:00Z")
