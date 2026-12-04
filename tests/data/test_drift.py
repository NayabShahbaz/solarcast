"""Drift monitoring on synthetic data: no network, no MLflow, nothing written outside tmp_path."""

import json

import numpy as np
import pandas as pd
import pytest

from solarcast import schemas as S
from solarcast.monitoring import drift

SITE_ID = "test_site"


def _weather(ts: pd.DatetimeIndex) -> pd.DataFrame:
    """Deterministic weather that repeats every year: same season -> same distribution."""
    hour = ts.hour.to_numpy()
    day = ts.dayofyear.to_numpy()
    sun = np.clip(np.sin((hour - 1) / 12 * np.pi), 0, None) * (hour >= 1) * (hour <= 13)
    cloud = 20 + 15 * np.sin(2 * np.pi * day / 7)
    ghi = 700 * sun * (1 - cloud / 200)
    return pd.DataFrame({
        S.TIMESTAMP: ts,
        S.SITE_ID: SITE_ID,
        S.SOURCE: "pvgis",
        S.IS_SIMULATED: True,
        S.GHI: ghi,
        S.GTI: 1.2 * ghi,
        S.TEMP: 12 + 8 * sun + np.sin(2 * np.pi * day / 5),
        S.CLOUD_COVER: cloud,
        S.REL_HUMIDITY: 55 + 10 * np.sin(2 * np.pi * day / 5),
        S.WIND_SPEED: 1.5 + 0.5 * np.sin(2 * np.pi * hour / 24 + day),
    })


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """Training years 2020-2022 (Nov-Dec) + a recent window ending 2026-12-04, same weather."""
    train = pd.concat(
        _weather(pd.date_range(f"{y}-11-01", f"{y}-12-31 23:00", freq="h", tz="UTC"))
        for y in (2020, 2021, 2022)
    )
    processed = tmp_path / "hourly.parquet"
    train.to_parquet(processed, index=False)
    recent_dir = tmp_path / "recent"
    recent_dir.mkdir()
    recent = _weather(pd.date_range("2026-11-20 19:00", "2026-12-04 18:00", freq="h", tz="UTC"))
    recent[S.SOURCE] = "pv_model"

    monkeypatch.setattr(drift, "PROCESSED_FILE", processed)
    monkeypatch.setattr(drift, "RECENT_DIR", recent_dir)
    monkeypatch.setattr(drift, "MONITORING_DIR", tmp_path / "monitoring")
    monkeypatch.setattr(drift, "simulated_sites", lambda: [{"site_id": SITE_ID}])
    monkeypatch.setattr(drift.storage, "maybe_upload", lambda *a, **k: None)

    def run(current: pd.DataFrame, simulate: bool = False) -> dict:
        current.to_parquet(recent_dir / f"{SITE_ID}.parquet", index=False)
        return drift.run_for_all_sites(simulate_drift=simulate)

    return run, recent


def test_unshifted_window_is_not_drift(setup):
    run, recent = setup
    out = run(recent)
    site = out["sites"][SITE_ID]
    assert site["drifted_columns"] == []
    assert site["decision"]["drifted"] is False
    assert out["drift_detected"] is False


def test_shifted_window_is_drift(setup):
    run, recent = setup
    out = run(recent, simulate=True)
    site = out["sites"][SITE_ID]
    assert site["decision"]["drifted"] is True
    assert site["drift_share"] > site["decision"]["threshold"]
    assert {S.GHI, S.GTI, S.CLOUD_COVER} <= set(site["drifted_columns"])
    assert out["drift_detected"] is True and out["simulated_drift"] is True
    assert site["current"]["demo_shift_applied"] is True


def test_summary_records_periods_and_decision(setup, tmp_path):
    run, recent = setup
    site = run(recent)["sites"][SITE_ID]

    ref = site["reference"]
    assert ref["years"] == [2020, 2021, 2022]  # training split only
    assert ref["day_of_year"]["pad_days"] == 14
    assert ref["day_of_year"]["from_md"] == "11-07"  # 2026-11-21 (first daylight) - 14 days
    assert ref["day_of_year"]["to_md"] == "12-18"    # 2026-12-04 + 14 days
    assert ref["from"].startswith("2020-11") and ref["to"].startswith("2022-12")
    assert ref["source"] == ["pvgis"] and ref["is_simulated"] == [True]

    cur = site["current"]
    assert cur["from"].startswith("2026-11-20") and cur["to"].startswith("2026-12-04T18")
    assert cur["rows_total"] == len(recent)
    assert cur["input"] == "recent_ingestion"
    assert cur["source"] == ["pv_model"] and cur["is_simulated"] == [True]

    dec = site["decision"]
    assert dec["rule"] == drift.DECISION_RULE and dec["threshold"] == 0.5
    assert set(site["columns"]) == set(drift.DRIFT_COLUMNS)

    saved = json.loads((tmp_path / "monitoring" / f"drift_{SITE_ID}_summary.json").read_text())
    assert saved["site_id"] == SITE_ID and saved["decision"] == dec
    assert (tmp_path / "monitoring" / f"drift_{SITE_ID}.html").exists()


def test_night_rows_are_excluded(setup):
    run, recent = setup
    night = recent[S.GHI] < 5
    odd_nights = recent.copy()
    # Nights that look nothing like the reference must not count: they are never compared.
    odd_nights.loc[night, [S.TEMP, S.REL_HUMIDITY, S.WIND_SPEED]] = [-40.0, 100.0, 30.0]
    site = run(odd_nights)["sites"][SITE_ID]
    assert site["decision"]["drifted"] is False
    assert site["current"]["rows_night_excluded"] == int(night.sum())
    assert site["current_rows"] == site["current"]["rows_daylight"] == int((~night).sum())
    assert site["reference"]["rows_night_excluded"] > 0


def test_daylight_filter_uses_ghi_threshold():
    df = pd.DataFrame({S.GHI: [0.0, 4.9, 5.0, 300.0]})
    assert drift._daylight(df)[S.GHI].tolist() == [5.0, 300.0]


def test_seasonal_reference_wraps_new_year():
    ts = pd.date_range("2020-01-01", "2022-12-31 23:00", freq="D", tz="UTC")
    train = pd.DataFrame({S.TIMESTAMP: ts})
    current = pd.DataFrame({S.TIMESTAMP: pd.date_range("2026-01-02", periods=5, freq="D",
                                                       tz="UTC")})
    months = set(drift.seasonal_reference(train, current)[S.TIMESTAMP].dt.month)
    assert months == {12, 1}
