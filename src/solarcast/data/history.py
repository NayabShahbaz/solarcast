"""[Member 1] Inference-ready history: the 168 hours that /predict needs.

The TFT forecasts one Lahore day (00:00-24:00 PKT) from the 168 hours just before it, the same
way the training windows are cut (`models/train_tft.select_daily_windows`: the first forecast
hour is local midnight = 19:00 UTC). This module cuts that window out of the rolling recent
file written by the daily ingestion, checks it, and writes:

  data/interim/history/<site_id>_<forecast_date>.parquet  the 168 rows, all processed columns
  data/interim/history/<site_id>_<forecast_date>.json     {site, forecast_date, history,
                                                            provenance} for the API

Generation in this window is SIMULATED (source=pv_model): calculated from observed weather with
the PV model, not measured at a real house. Every row carries is_simulated=True and the JSON
repeats it in `provenance`, so the API and dashboard can say so.

Run:
  python -m solarcast.data.history                      # tomorrow, from data/interim/recent/
  python -m solarcast.data.history --date 2026-12-05
  python -m solarcast.data.history --fetch              # run the daily ingestion first (network)
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import date
from pathlib import Path

import pandas as pd

from solarcast import schemas as S
from solarcast.config import INTERIM_DIR, params
from solarcast.data import validate

log = logging.getLogger(__name__)

RECENT_DIR = INTERIM_DIR / "recent"  # measured (analysed) hours only: drift + errors read it
# The hours between the daily run and the forecast start (the evening, at night) exist only as
# Open-Meteo forecasts. They are kept apart from the recent file so they are never taken for
# actuals; the history window needs them, and the next run replaces them with analysed values.
RECENT_FORECAST_DIR = INTERIM_DIR / "recent_forecast"
HISTORY_DIR = INTERIM_DIR / "history"

# Columns sent to the API: what the TFT reads (generation + the six weather inputs), plus the
# labels that say where the generation came from.
REQUEST_COLUMNS = [S.TIMESTAMP, S.GENERATION_KWH, *S.WEATHER_COLUMNS,
                   S.SOURCE, S.IS_SIMULATED, S.IS_IMPUTED]


class HistoryError(ValueError):
    """The window can't be used for a forecast (missing hours, duplicates, failed checks)."""


def history_hours() -> int:
    return int(params()["window"]["history_hours"])


def default_forecast_date(now: pd.Timestamp | None = None) -> date:
    """Tomorrow in Lahore time: the daily run (20:00 PKT) prepares the next day's forecast."""
    tz = params()["data"]["timezone"]
    today = (now or pd.Timestamp.now(tz=tz)).tz_convert(tz).normalize()
    return (today + pd.Timedelta(days=1)).date()


def forecast_start(forecast_date: date | str) -> pd.Timestamp:
    """First forecast hour in UTC: local midnight of `forecast_date` (19:00 UTC the day before)."""
    tz = params()["data"]["timezone"]
    return pd.Timestamp(str(forecast_date)).tz_localize(tz).tz_convert("UTC")


def _ranges(stamps: list[pd.Timestamp]) -> str:
    """'2026-11-30 03:00 to 05:00 (3 h), ...' for readable error messages."""
    if not stamps:
        return ""
    out, first, prev = [], stamps[0], stamps[0]
    for ts in [*stamps[1:], None]:
        if ts is not None and ts - prev == pd.Timedelta(hours=1):
            prev = ts
            continue
        n = int((prev - first) / pd.Timedelta(hours=1)) + 1
        out.append(f"{first:%Y-%m-%d %H:%M} to {prev:%H:%M} UTC ({n} h)")
        if ts is not None:
            first = prev = ts
    return ", ".join(out)


def cut_window(recent: pd.DataFrame, forecast_date: date | str,
               hours: int | None = None) -> pd.DataFrame:
    """The `hours` rows before the forecast start, checked. Raises HistoryError if unusable."""
    hours = hours or history_hours()
    start = forecast_start(forecast_date)
    first = start - pd.Timedelta(hours=hours)
    ts = pd.to_datetime(recent[S.TIMESTAMP], utc=True)
    window = recent[(ts >= first) & (ts < start)].copy()
    window[S.TIMESTAMP] = pd.to_datetime(window[S.TIMESTAMP], utc=True)
    window = window.sort_values(S.TIMESTAMP).reset_index(drop=True)

    problems = []
    if window[S.SITE_ID].nunique() > 1:
        problems.append(f"more than one site: {sorted(window[S.SITE_ID].unique())}")
    dup = window[window.duplicated([S.SITE_ID, S.TIMESTAMP], keep=False)][S.TIMESTAMP]
    if len(dup):
        problems.append(f"duplicate hours: {_ranges(sorted(dup.unique()))}")
    expected = pd.date_range(first, start, freq="1h", inclusive="left")
    missing = expected.difference(pd.DatetimeIndex(window[S.TIMESTAMP]))
    if len(missing):
        problems.append(f"missing {len(missing)} of {hours} hours: {_ranges(list(missing))}")
    if problems:
        raise HistoryError(
            f"history for {forecast_date} ({first:%Y-%m-%d %H:%M} to {start:%Y-%m-%d %H:%M} UTC) "
            "is not usable:\n- " + "\n- ".join(problems)
        )

    # Same Pandera contract as the training data: nulls, ranges, capacity, night = 0, labels.
    try:
        window = validate.validate_processed(window)
    except Exception as e:  # pandera SchemaErrors
        raise HistoryError(
            f"history for {forecast_date} failed validation:\n{validate.failure_summary(e)}"
        ) from e
    return window


def provenance(window: pd.DataFrame, forecast_date: date | str,
               observed_until: pd.Timestamp | None = None) -> dict:
    """Where the window came from. `observed_until`: hours from then on use forecast weather."""
    sources = sorted(window[S.SOURCE].unique())
    simulated = bool(window[S.IS_SIMULATED].all())
    info = {
        "forecast_date": str(forecast_date),
        "forecast_start_utc": f"{forecast_start(forecast_date):%Y-%m-%dT%H:%M:%SZ}",
        "history_from_utc": f"{window[S.TIMESTAMP].min():%Y-%m-%dT%H:%M:%SZ}",
        "history_to_utc": f"{window[S.TIMESTAMP].max():%Y-%m-%dT%H:%M:%SZ}",
        "hours": len(window),
        "generation_source": sources[0] if len(sources) == 1 else sources,
        "is_simulated": simulated,
        "imputed_hours": int(window[S.IS_IMPUTED].sum()),
        "weather_source": "open_meteo",
    }
    if simulated:
        info["note"] = ("Generation is simulated (PV model on observed weather), "
                        "not measured at a real house.")
    if observed_until is not None:
        later = window[S.TIMESTAMP] >= observed_until
        info["weather_forecast_hours"] = int(later.sum())  # night hours after the daily run
    return info


def to_request(window: pd.DataFrame, site: dict, forecast_date: date | str,
               observed_until: pd.Timestamp | None = None) -> dict:
    """Request body for /predict: site details + 168 contiguous hours (no future weather)."""
    rows = window[REQUEST_COLUMNS].copy()
    rows[S.TIMESTAMP] = rows[S.TIMESTAMP].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "site": {S.SITE_ID: site["site_id"], S.PANEL_CAPACITY_KW: float(site["panel_capacity_kw"])},
        "forecast_date": str(forecast_date),
        "history": rows.to_dict(orient="records"),
        "provenance": provenance(window, forecast_date, observed_until),
    }


def save(window: pd.DataFrame, request: dict, site_id: str,
         forecast_date: date | str, out_dir: Path | None = None) -> dict[str, Path]:
    out_dir = out_dir or HISTORY_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{site_id}_{forecast_date}"
    parquet, js = out_dir / f"{stem}.parquet", out_dir / f"{stem}.json"
    window.to_parquet(parquet, index=False)
    js.write_text(json.dumps(request, indent=2) + "\n", encoding="utf-8", newline="\n")
    return {"history": parquet, "request": js}


def with_forecast_hours(recent: pd.DataFrame, tail: pd.DataFrame | None
                        ) -> tuple[pd.DataFrame, pd.Timestamp | None]:
    """Measured hours plus the forecast hours that come after them.

    Returns (rows, observed_until). A forecast hour is only used where no measured hour exists,
    so a stale tail can never replace data. observed_until is the first forecast hour used.
    """
    if tail is None or tail.empty:
        return recent, None
    have = pd.DatetimeIndex(pd.to_datetime(recent[S.TIMESTAMP], utc=True))
    extra = tail[~pd.to_datetime(tail[S.TIMESTAMP], utc=True).isin(have)]
    if extra.empty:
        return recent, None
    rows = pd.concat([recent, extra], ignore_index=True)
    return rows, pd.to_datetime(extra[S.TIMESTAMP], utc=True).min()


def build_for_site(site: dict, forecast_date: date | str | None = None,
                   recent: pd.DataFrame | None = None,
                   observed_until: pd.Timestamp | None = None,
                   out_dir: Path | None = None) -> dict[str, Path]:
    """Cut, check and save the history for one site. Reads the rolling recent file by default,
    plus the evening forecast hours the last daily run saved next to it."""
    forecast_date = forecast_date or default_forecast_date()
    if recent is None:
        path = RECENT_DIR / f"{site['site_id']}.parquet"
        if not path.exists():
            raise HistoryError(f"{path} not found: run the daily ingestion first (--fetch)")
        tail_path = RECENT_FORECAST_DIR / f"{site['site_id']}.parquet"
        tail = pd.read_parquet(tail_path) if tail_path.exists() else None
        recent, observed_until = with_forecast_hours(pd.read_parquet(path), tail)
    window = cut_window(recent, forecast_date)
    request = to_request(window, site, forecast_date, observed_until)
    paths = save(window, request, site["site_id"], forecast_date, out_dir)
    log.info("%s: history for %s -> %s", site["site_id"], forecast_date, paths["request"])
    return paths


def main(argv: list[str] | None = None) -> None:
    from solarcast.data import pipeline

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--site", help="site_id (default: every simulated site)")
    ap.add_argument("--date", help="forecast date YYYY-MM-DD, Lahore time (default: tomorrow)")
    ap.add_argument("--fetch", action="store_true",
                    help="run the daily ingestion first (needs the network)")
    a = ap.parse_args(argv)
    if a.fetch and a.date:
        ap.error("--fetch always prepares tomorrow's history; leave out --date")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    sites = [s for s in pipeline.simulated_sites() if a.site in (None, s["site_id"])]
    if not sites:
        raise SystemExit(f"unknown simulated site {a.site!r}")
    for site in sites:
        if a.fetch:
            paths = pipeline.ingest_daily(site)
            print(f"{site['site_id']}: {paths['request']}")
            continue
        paths = build_for_site(site, a.date)
        print(f"{site['site_id']}: {paths['request']}")


if __name__ == "__main__":
    main()
