"""Inference-ready history (data/history.py): the 168 hours that /predict gets."""

import json
from pathlib import Path

import pandas as pd
import pytest

from solarcast import schemas as S
from solarcast.data import history, preprocess

FIXTURE = Path(__file__).parents[1] / "fixtures" / "history_request_lahore_pvgis_01.json"
FORECAST_DATE = "2023-01-09"  # fixture data: 2023-01-01 .. 2023-01-10 UTC


@pytest.fixture
def recent(weather_raw, generation_raw, site):
    """A recent file like the daily ingestion writes: PV-model generation, labelled simulated."""
    gen = generation_raw.assign(**{S.SOURCE: "pv_model"})
    return preprocess.build_site_dataset(weather_raw, gen, site)


def test_forecast_starts_at_lahore_midnight():
    assert history.forecast_start("2026-12-05") == pd.Timestamp("2026-12-04 19:00", tz="UTC")


def test_default_forecast_date_is_tomorrow_in_lahore():
    late_evening_utc = pd.Timestamp("2026-12-04 20:30", tz="UTC")  # already 01:30 on the 5th
    assert str(history.default_forecast_date(late_evening_utc)) == "2026-12-06"


def test_window_is_168_contiguous_hours_before_the_forecast(recent):
    w = history.cut_window(recent, FORECAST_DATE)
    start = history.forecast_start(FORECAST_DATE)
    assert len(w) == 168
    assert w[S.TIMESTAMP].iloc[-1] == start - pd.Timedelta(hours=1)
    assert (w[S.TIMESTAMP].diff().dropna() == pd.Timedelta(hours=1)).all()


def test_missing_hour_is_rejected_and_named(recent):
    start = history.forecast_start(FORECAST_DATE)
    gap = start - pd.Timedelta(hours=30)
    with pytest.raises(history.HistoryError, match=r"missing 1 of 168 hours.*\(1 h\)"):
        history.cut_window(recent[recent[S.TIMESTAMP] != gap], FORECAST_DATE)


def test_not_enough_history_is_rejected(recent):
    with pytest.raises(history.HistoryError, match="missing"):
        history.cut_window(recent, "2023-01-03")  # only ~2 days of data before it


def test_duplicate_hour_is_rejected(recent):
    dup = pd.concat([recent, recent.iloc[[100]]])
    with pytest.raises(history.HistoryError, match="duplicate hours"):
        history.cut_window(dup, FORECAST_DATE)


def test_values_that_break_the_data_contract_are_rejected(recent):
    bad = recent.copy()
    noon = bad.index[bad[S.TIMESTAMP] == pd.Timestamp("2023-01-05 07:00", tz="UTC")]
    bad.loc[noon, S.GENERATION_KWH] = 50.0  # inside the window, > 1.1 x 10 kW capacity
    with pytest.raises(history.HistoryError, match="failed validation"):
        history.cut_window(bad, FORECAST_DATE)


def test_request_is_json_and_labelled_simulated(recent, site, tmp_path):
    observed_until = history.forecast_start(FORECAST_DATE) - pd.Timedelta(hours=4)
    paths = history.build_for_site(site, FORECAST_DATE, recent=recent,
                                   observed_until=observed_until, out_dir=tmp_path)
    r = json.loads(paths["request"].read_text(encoding="utf-8"))
    assert r["site"] == {S.SITE_ID: site["site_id"], S.PANEL_CAPACITY_KW: 10.0}
    assert len(r["history"]) == 168
    assert list(r["history"][0]) == history.REQUEST_COLUMNS
    assert r["history"][-1][S.TIMESTAMP] == "2023-01-08T18:00:00Z"
    assert all(row[S.IS_SIMULATED] for row in r["history"])
    p = r["provenance"]
    assert p["is_simulated"] is True and p["generation_source"] == "pv_model"
    assert p["weather_forecast_hours"] == 4 and "not measured" in p["note"]
    assert len(pd.read_parquet(paths["history"])) == 168


def test_committed_sample_request_matches_the_contract():
    """tests/fixtures sample (a real daily run) that Member 2 uses for /predict tests."""
    r = json.loads(FIXTURE.read_text(encoding="utf-8"))
    rows = pd.DataFrame(r["history"])
    ts = pd.to_datetime(rows[S.TIMESTAMP], utc=True)
    start = history.forecast_start(r["forecast_date"])
    assert len(rows) == 168 and list(rows.columns) == history.REQUEST_COLUMNS
    assert ts.iloc[-1] == start - pd.Timedelta(hours=1)
    assert (ts.diff().dropna() == pd.Timedelta(hours=1)).all()
    assert rows.notna().all().all() and rows[S.IS_SIMULATED].all()
    assert r["site"][S.PANEL_CAPACITY_KW] > 0
