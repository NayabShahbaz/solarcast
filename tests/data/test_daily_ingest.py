"""Daily ingestion (pipeline.ingest_daily), offline: measured vs forecast hours, gap backfill."""

import json

import pandas as pd
import pytest

from solarcast import schemas as S
from solarcast.data import history, pipeline
from solarcast.data.ingest import open_meteo

# Fixture weather: 2023-01-01 00:00 .. 2023-01-10 23:00 UTC. The run is at 20:00 PKT on 8 Jan
# = 15:00 UTC; tomorrow's forecast starts at 9 Jan 00:00 PKT = 8 Jan 19:00 UTC.
RUN = pd.Timestamp("2023-01-08 20:00", tz="Asia/Karachi")
OBSERVED_UNTIL = pd.Timestamp("2023-01-08 15:00", tz="UTC")
FORECAST_START = pd.Timestamp("2023-01-08 19:00", tz="UTC")


@pytest.fixture
def daily(monkeypatch, tmp_path, weather_raw):
    """ingest_daily with every path in tmp_path, a fake Open-Meteo and no uploads."""
    calls = []

    def fake_fetch(site, past_days, forecast_days):
        calls.append(past_days)
        return weather_raw.copy()

    monkeypatch.setattr(open_meteo, "fetch_forecast", fake_fetch)
    monkeypatch.setattr(pipeline, "load_metadata", lambda: {"pv_model_k": {"test_site": 0.9}})
    monkeypatch.setattr(pipeline.storage, "maybe_upload", lambda *a, **k: None)
    monkeypatch.setattr(pipeline, "INTERIM_DIR", tmp_path)
    monkeypatch.setattr(pipeline, "RECENT_DIR", tmp_path / "recent")
    monkeypatch.setattr(pipeline, "FORECAST_DIR", tmp_path / "forecast_inputs")
    monkeypatch.setattr(history, "RECENT_DIR", tmp_path / "recent")
    monkeypatch.setattr(history, "RECENT_FORECAST_DIR", tmp_path / "recent_forecast")
    monkeypatch.setattr(history, "HISTORY_DIR", tmp_path / "history")
    return calls


def _ts(df):
    return pd.to_datetime(df[S.TIMESTAMP], utc=True)


def test_forecast_hours_never_enter_the_recent_file(daily, site):
    paths = pipeline.ingest_daily(site, today_local=RUN)
    recent = pd.read_parquet(paths["recent"])
    tail = pd.read_parquet(paths["recent_forecast"])
    assert _ts(recent).max() == OBSERVED_UNTIL - pd.Timedelta(hours=1)
    # the evening hours 15:00-18:00 UTC are kept apart, for the history window only
    assert list(_ts(tail)) == list(pd.date_range(OBSERVED_UNTIL, FORECAST_START, freq="1h",
                                                 inclusive="left"))
    request = json.loads(paths["request"].read_text(encoding="utf-8"))
    assert len(request["history"]) == 168
    assert request["provenance"]["weather_forecast_hours"] == 4


def test_history_cli_path_rejoins_the_forecast_hours(daily, site, tmp_path):
    pipeline.ingest_daily(site, today_local=RUN)
    # reading from disk (python -m solarcast.data.history) still gets all 168 hours
    paths = history.build_for_site(site, "2023-01-09", out_dir=tmp_path / "again")
    p = json.loads(paths["request"].read_text(encoding="utf-8"))["provenance"]
    assert p["hours"] == 168 and p["weather_forecast_hours"] == 4


def test_old_forecast_rows_are_dropped_from_an_existing_file(daily, site, recent_old):
    recent_old(until="2023-01-09 05:00")  # written by the old code: hours past the run time
    paths = pipeline.ingest_daily(site, today_local=RUN)
    assert _ts(pd.read_parquet(paths["recent"])).max() < OBSERVED_UNTIL


def test_a_hole_in_the_recent_file_is_backfilled(daily, site, recent_old):
    recent_old(until="2023-01-08 14:00", hole=("2023-01-02 00:00", "2023-01-03 12:00"))
    paths = pipeline.ingest_daily(site, today_local=RUN)
    assert daily[-1] >= pipeline.min_past_days()  # the hole is within the minimum
    ts = _ts(pd.read_parquet(paths["recent"]))
    assert ts.is_monotonic_increasing and not ts.duplicated().any()
    assert pd.Timestamp("2023-01-02 12:00", tz="UTC") in set(ts)  # hole filled


@pytest.fixture
def recent_old(weather_raw, generation_raw, site, tmp_path):
    """Write a pre-existing recent file (optionally with a hole)."""
    def write(until, hole=None):
        from solarcast.data import preprocess
        gen = generation_raw.assign(**{S.SOURCE: "pv_model"})
        df = preprocess.build_site_dataset(weather_raw, gen, site)
        keep = df[S.TIMESTAMP] <= pd.Timestamp(until, tz="UTC")
        if hole:
            keep &= ~df[S.TIMESTAMP].between(*(pd.Timestamp(h, tz="UTC") for h in hole))
        (tmp_path / "recent").mkdir(exist_ok=True)
        df[keep].to_parquet(tmp_path / "recent" / f"{site['site_id']}.parquet", index=False)
    return write


# ------------------------------------------------------------------ lookback_days on its own
def _hours(start, end):
    return pd.DataFrame({S.TIMESTAMP: pd.date_range(start, end, freq="1h", tz="UTC")})


NOW = pd.Timestamp("2026-12-04 15:00", tz="UTC")


def test_lookback_minimum_without_a_file():
    assert pipeline.lookback_days(None, NOW) == pipeline.min_past_days()


def test_lookback_minimum_when_complete():
    assert pipeline.lookback_days(_hours("2026-10-01", "2026-12-04 14:00"), NOW) == \
        pipeline.min_past_days()


def test_lookback_reaches_the_oldest_hole():
    df = _hours("2026-10-01", "2026-12-04 14:00")
    df = df[~df[S.TIMESTAMP].between(pd.Timestamp("2026-11-05 19:00", tz="UTC"),
                                     pd.Timestamp("2026-11-25 23:00", tz="UTC"))]
    assert pipeline.lookback_days(df, NOW) == 30  # 29 days and 20 h back, rounded up, +1


def test_lookback_covers_the_time_since_the_last_run():
    assert pipeline.lookback_days(_hours("2026-10-01", "2026-11-14 14:00"), NOW) == 21  # exactly 20 days, +1


def test_lookback_never_exceeds_the_api_limit():
    df = _hours("2026-06-01", "2026-12-04 14:00")
    hole = df[S.TIMESTAMP].between(pd.Timestamp("2026-07-01", tz="UTC"),
                                   pd.Timestamp("2026-09-10", tz="UTC"))
    df = df[~hole]  # starts before the 92-day reach: only its recent part can be filled
    assert pipeline.lookback_days(df, NOW) == pipeline.MAX_PAST_DAYS
