"""[Member 1] Evidently data drift on model INPUTS (weather features), per site.

Reference = training data (split.train_end and earlier) from the SAME season: day-of-year within
            +/- `current_window_days` of the current dates, in every training year. Comparing two
            weeks of November with a whole year would flag drift every day from seasonality alone.
Current   = the most recent `monitoring.current_window_days` of ingested inputs
            (data/interim/recent). If daily ingestion hasn't run yet, the last window of the
            processed test split is used instead, and labelled as such.
Only daylight hours (GHI >= data.night_ghi_threshold_wm2) are compared on both sides: nights are
all zero irradiance, so they would dilute real drift and must never count as drift themselves.

Hours after the run time are dropped from the current window: the daily file also holds the
rest of today from the weather forecast, which is not observed weather yet.

Per column: normed Wasserstein distance (Evidently), drifted when >= that column's threshold.
Thresholds are calibrated on every run, for the current season: the same score is computed for
"normal" windows of past years (same dates, shifted by `calibration_offsets_days`, each year
compared with the other training years), and the threshold is the `drift_threshold_quantile` of
those scores, never below `drift_threshold_floor` (Evidently's default 0.1). A score above it is
bigger than ordinary year-to-year weather differences. With a fixed 0.1, a week of perfectly
normal 2023 weather already counted as drift.
A site has drifted when the share of drifted columns is above `drift_share_threshold`.
Retraining needs more than one drifted run: see errors.should_retrain.

simulate_drift=True applies a controlled smog-like shift (less irradiance, more cloud and
humidity) to the current window, to demonstrate the drift -> retraining path.

Check without retraining (never trains, never touches MLflow):
  python -m solarcast.monitoring.drift               # drift + errors + decision -> latest.json
  python -m solarcast.monitoring.drift --demo-drift  # same, on the controlled shift
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from solarcast import schemas as S
from solarcast.config import REPORTS_DIR, params
from solarcast.data import storage
from solarcast.data.pipeline import PROCESSED_FILE, RECENT_DIR, simulated_sites

log = logging.getLogger(__name__)

MONITORING_DIR = REPORTS_DIR / "monitoring"
DRIFT_COLUMNS = list(S.WEATHER_COLUMNS)
DECISION_RULE = "drift_share > monitoring.drift_share_threshold"
COLUMN_RULE = ("per column: normed Wasserstein distance >= threshold; threshold = "
               "max(drift_threshold_floor, drift_threshold_quantile of the scores of normal "
               "past windows of the same season)")


def _daylight(df: pd.DataFrame) -> pd.DataFrame:
    return df[df[S.GHI] >= params()["data"]["night_ghi_threshold_wm2"]]


def _pad() -> int:
    return params()["monitoring"]["current_window_days"]


def _doy(ts: pd.Series) -> pd.Series:
    """Day of year folded into 1..365 (29 Feb and 31 Dec of leap years share a slot)."""
    return (ts.dt.dayofyear - 1) % 365 + 1


def _season(doys, pad: int) -> set[int]:
    """Every day of year within +/- pad days of any of `doys`, wrapping over new year."""
    return {(int(d) - 1 + o) % 365 + 1 for d in set(doys) for o in range(-pad, pad + 1)}


def _train(df: pd.DataFrame) -> pd.DataFrame:
    train_end = pd.Timestamp(params()["split"]["train_end"], tz="UTC") + pd.Timedelta(days=1)
    return df[df[S.TIMESTAMP] < train_end]


def seasonal_reference(processed: pd.DataFrame, current: pd.DataFrame) -> pd.DataFrame:
    """Training rows whose day of year is within +/- current_window_days of the current dates."""
    train = _train(processed)
    return train[_doy(train[S.TIMESTAMP]).isin(_season(_doy(current[S.TIMESTAMP]), _pad()))]


def current_window(site_id: str, processed: pd.DataFrame,
                   now: pd.Timestamp | None = None) -> tuple[pd.DataFrame, str, int]:
    """Last current_window_days of finished hours. Returns (rows, input label, future rows cut)."""
    days = params()["monitoring"]["current_window_days"]
    recent_path = RECENT_DIR / f"{site_id}.parquet"
    if recent_path.exists():
        df, label = pd.read_parquet(recent_path), "recent_ingestion"
    else:
        df, label = processed[processed[S.SITE_ID] == site_id], "processed_test_split_fallback"
    now = (now or pd.Timestamp.now(tz="UTC")).floor("h")  # the hour now running isn't over
    future = df[S.TIMESTAMP] >= now
    df = df[~future]
    end = df[S.TIMESTAMP].max()
    return df[df[S.TIMESTAMP] > end - pd.Timedelta(days=days)], label, int(future.sum())


def normed_wasserstein(reference: pd.Series, current: pd.Series) -> float:
    """Same score as Evidently's "wasserstein" test: distance / std of the reference."""
    norm = max(float(np.std(reference)), 0.001)
    return float(stats.wasserstein_distance(reference, current)) / norm


def calibrate_thresholds(site_rows: pd.DataFrame, current: pd.DataFrame) -> dict:
    """Per-column thresholds from normal past windows of the same season (daylight rows only).

    For every year in the processed data (training years and the held-out year) and every
    offset, the window = that year's days matching the current days shifted by the offset.
    It is compared with the same season in the OTHER training years, exactly like a real run.
    """
    cfg = params()["monitoring"]
    floor, q = cfg["drift_threshold_floor"], cfg["drift_threshold_quantile"]
    day = _daylight(site_rows)
    train = _train(day)
    doy_all, years = _doy(day[S.TIMESTAMP]), day[S.TIMESTAMP].dt.year
    cur_doys = set(_doy(current[S.TIMESTAMP]))
    scores: dict[str, list[float]] = {c: [] for c in DRIFT_COLUMNS}
    used = []
    for year in sorted(years.unique()):
        others = train[train[S.TIMESTAMP].dt.year != year]
        for k in cfg["calibration_offsets_days"]:
            doys = {(d - 1 + k) % 365 + 1 for d in cur_doys}
            window = day[(years == year) & doy_all.isin(doys)]
            ref = others[_doy(others[S.TIMESTAMP]).isin(_season(doys, _pad()))]
            if len(window) < 0.5 * len(current) or ref.empty:  # edge of the data: too short
                continue
            used.append({"year": int(year), "offset_days": int(k)})
            for c in DRIFT_COLUMNS:
                scores[c].append(normed_wasserstein(ref[c], window[c]))
    enough = len(used) >= cfg["calibration_min_windows"]
    columns = {}
    for c, s in scores.items():
        p = float(np.quantile(s, q)) if enough else floor
        columns[c] = {"threshold": round(max(floor, p), 4),
                      "normal_median": round(float(np.median(s)), 4) if s else None,
                      "normal_max": round(float(np.max(s)), 4) if s else None}
    return {
        "method": "wasserstein (normed)",
        "quantile": q,
        "floor": floor,
        "windows": len(used),
        "years": sorted({w["year"] for w in used}),
        "offsets_days": cfg["calibration_offsets_days"],
        "calibrated": enough,  # False -> too few past windows, every column uses the floor
        "columns": columns,
    }


def apply_demo_drift(df: pd.DataFrame) -> pd.DataFrame:
    """Controlled winter-smog-like shift: -40% irradiance, +30 pp cloud, +20 pp humidity."""
    out = df.copy()
    out[S.GHI] *= 0.6
    out[S.GTI] *= 0.6
    out[S.CLOUD_COVER] = (out[S.CLOUD_COVER] + 30).clip(upper=100)
    out[S.REL_HUMIDITY] = (out[S.REL_HUMIDITY] + 20).clip(upper=100)
    return out


def _doy_label(doy: int) -> str:
    """Day-of-year as MM-DD (non-leap calendar), wrapped into 1..365."""
    doy = (doy - 1) % 365 + 1
    return (pd.Timestamp("2021-01-01") + pd.Timedelta(days=doy - 1)).strftime("%m-%d")


def _values(df: pd.DataFrame, col: str) -> list:
    return sorted(df[col].dropna().unique().tolist()) if col in df else []


def describe_reference(all_rows: pd.DataFrame, daylight: pd.DataFrame,
                       current: pd.DataFrame) -> dict:
    lo = int(_doy(current[S.TIMESTAMP].iloc[[0]]).iloc[0]) - _pad()  # current is time-sorted
    hi = int(_doy(current[S.TIMESTAMP].iloc[[-1]]).iloc[0]) + _pad()
    ts = daylight[S.TIMESTAMP]
    return {
        "split": f"train (timestamp <= split.train_end {params()['split']['train_end']})",
        "years": sorted(int(y) for y in ts.dt.year.unique()),
        "day_of_year": {"from": (lo - 1) % 365 + 1, "to": (hi - 1) % 365 + 1,
                        "from_md": _doy_label(lo), "to_md": _doy_label(hi),
                        "pad_days": _pad()},
        "from": ts.min().isoformat() if len(ts) else None,
        "to": ts.max().isoformat() if len(ts) else None,
        "rows_total": len(all_rows),
        "rows_daylight": len(daylight),
        "rows_night_excluded": len(all_rows) - len(daylight),
        "source": _values(daylight, S.SOURCE),
        "is_simulated": _values(daylight, S.IS_SIMULATED),
    }


def describe_current(all_rows: pd.DataFrame, daylight: pd.DataFrame, label: str,
                     simulate_drift: bool, future_rows: int = 0) -> dict:
    ts = all_rows[S.TIMESTAMP]
    expected = _pad() * 24
    return {
        "window_days": _pad(),
        "from": ts.min().isoformat(),
        "to": ts.max().isoformat(),
        "hours_expected": expected,
        "hours_missing": max(0, expected - len(all_rows)),  # gaps in the daily file
        "future_rows_dropped": future_rows,  # forecast hours after the run time, not compared
        "rows_total": len(all_rows),
        "rows_daylight": len(daylight),
        "rows_night_excluded": len(all_rows) - len(daylight),
        "input": label,  # recent_ingestion | processed_test_split_fallback
        "source": _values(all_rows, S.SOURCE),  # e.g. ["pv_model"] for simulated recent actuals
        "is_simulated": _values(all_rows, S.IS_SIMULATED),
        "demo_shift_applied": simulate_drift,
    }


def drift_decision(share: float) -> dict:
    thr = params()["monitoring"]["drift_share_threshold"]
    return {"drifted": bool(share > thr), "drift_share": share, "threshold": thr,
            "rule": DECISION_RULE, "column_rule": COLUMN_RULE}


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(REPORTS_DIR.parent).as_posix())
    except ValueError:
        return str(path)


def run_drift_report(reference: pd.DataFrame, current: pd.DataFrame, name: str,
                     thresholds: dict[str, float] | None = None) -> dict:
    """Run Evidently, save HTML + raw JSON to reports/monitoring/, return a stable summary dict."""
    from solarcast.monitoring import _evidently

    MONITORING_DIR.mkdir(parents=True, exist_ok=True)
    html = MONITORING_DIR / f"drift_{name}.html"
    result = _evidently.data_drift(reference[DRIFT_COLUMNS], current[DRIFT_COLUMNS], html,
                                   thresholds)
    storage.maybe_upload(html, storage.key("monitoring", html.name))
    return result | {"report_html": _rel(html)}


def run_for_all_sites(simulate_drift: bool = False, now: pd.Timestamp | None = None) -> dict:
    if not PROCESSED_FILE.exists():
        raise FileNotFoundError(f"{PROCESSED_FILE} missing - run ingestion (history) or dvc pull")
    processed = pd.read_parquet(PROCESSED_FILE)
    out = {"run_at": datetime.now(UTC).isoformat(timespec="seconds"),
           "simulated_drift": simulate_drift, "sites": {}}
    for site in simulated_sites():
        sid = site["site_id"]
        name = f"{sid}_demo" if simulate_drift else sid
        site_rows = processed[processed[S.SITE_ID] == sid]
        current_all, label, future = current_window(sid, processed, now)
        if future:
            log.info("%s: %d forecast hours after the run time left out", sid, future)
        if simulate_drift:
            current_all = apply_demo_drift(current_all)
        current = _daylight(current_all)
        reference_all = seasonal_reference(site_rows, current)
        reference = _daylight(reference_all)
        calibration = calibrate_thresholds(site_rows, current)
        thresholds = {c: v["threshold"] for c, v in calibration["columns"].items()}
        summary = run_drift_report(reference, current, name, thresholds)
        site_out = summary | {
            # flat keys kept for the dashboard contract and errors.should_retrain
            "reference_rows": len(reference),
            "current_rows": len(current),
            "current_from": current_all[S.TIMESTAMP].min().isoformat(),
            "current_to": current_all[S.TIMESTAMP].max().isoformat(),
            "current_source": label,
            "simulated_drift": simulate_drift,
            "reference": describe_reference(reference_all, reference, current),
            "current": describe_current(current_all, current, label, simulate_drift, future),
            "calibration": calibration,
            "decision": drift_decision(summary["drift_share"]),
        }
        path = MONITORING_DIR / f"drift_{name}_summary.json"
        path.write_text(json.dumps({"run_at": out["run_at"], "site_id": sid} | site_out,
                                   indent=2), encoding="utf-8")
        storage.maybe_upload(path, storage.key("monitoring", path.name))
        out["sites"][sid] = site_out | {"summary_json": _rel(path)}
        log.info("%s drift: share=%.2f drifted=%s decision=%s", sid, summary["drift_share"],
                 summary["drifted_columns"], site_out["decision"]["drifted"])
    out["drift_detected"] = any(s["decision"]["drifted"] for s in out["sites"].values())
    return out


def check(simulate_drift: bool = False) -> dict:
    """Drift + forecast errors + retrain decision -> latest.json / history.jsonl. Never trains."""
    from solarcast.monitoring import errors

    drift_summary = run_for_all_sites(simulate_drift=simulate_drift)
    error_summary = errors.run_for_all_sites()
    decision = errors.should_retrain(drift_summary, error_summary,
                                     history=errors.load_history())
    training = {"status": "check_only",
                "detail": "solarcast.monitoring.drift check: retraining is never started here"}
    return errors.write_monitoring_summary(drift_summary, error_summary, decision, training)


if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(description="Drift check without retraining")
    ap.add_argument("--demo-drift", action="store_true")
    record = check(simulate_drift=ap.parse_args().demo_drift)
    print(json.dumps({"drift_detected": record["drift"]["drift_detected"],
                      "decision": record["decision"]}, indent=2))
