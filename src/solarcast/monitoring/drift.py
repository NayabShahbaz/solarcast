"""[Member 1] Evidently data drift on model INPUTS (weather features), per site.

Reference = training data (split.train_end and earlier) from the SAME season: day-of-year within
            +/- `current_window_days` of the current dates, in every training year. Comparing two
            weeks of November with a whole year would flag drift every day from seasonality alone.
Current   = the most recent `monitoring.current_window_days` of ingested inputs
            (data/interim/recent). If daily ingestion hasn't run yet, the last window of the
            processed test split is used instead, and labelled as such.
Only daylight hours (GHI >= data.night_ghi_threshold_wm2) are compared on both sides: nights are
all zero irradiance, so they would dilute real drift and must never count as drift themselves.

Decision: per column, Evidently's drift test (normed Wasserstein distance >= 0.1 on large samples,
K-S p-value < 0.05 on small ones). A site has drifted when the share of drifted columns is above
`monitoring.drift_share_threshold`. Retraining needs more than one drifted run: see
errors.should_retrain.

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

import pandas as pd

from solarcast import schemas as S
from solarcast.config import REPORTS_DIR, params
from solarcast.data import storage
from solarcast.data.pipeline import PROCESSED_FILE, RECENT_DIR, simulated_sites

log = logging.getLogger(__name__)

MONITORING_DIR = REPORTS_DIR / "monitoring"
DRIFT_COLUMNS = list(S.WEATHER_COLUMNS)
DECISION_RULE = "drift_share > monitoring.drift_share_threshold"
COLUMN_RULE = ("Evidently per-column test: normed Wasserstein distance >= 0.1 "
               "(or K-S p-value < 0.05 on small samples)")


def _daylight(df: pd.DataFrame) -> pd.DataFrame:
    return df[df[S.GHI] >= params()["data"]["night_ghi_threshold_wm2"]]


def seasonal_window(current: pd.DataFrame) -> tuple[int, int]:
    """Day-of-year range [lo, hi] of the current dates +/- current_window_days (may pass 1/366)."""
    pad = params()["monitoring"]["current_window_days"]
    doy_cur = current[S.TIMESTAMP].dt.dayofyear
    return int(doy_cur.min()) - pad, int(doy_cur.max()) + pad


def seasonal_reference(processed: pd.DataFrame, current: pd.DataFrame) -> pd.DataFrame:
    train_end = pd.Timestamp(params()["split"]["train_end"], tz="UTC") + pd.Timedelta(days=1)
    train = processed[processed[S.TIMESTAMP] < train_end]
    lo, hi = seasonal_window(current)
    doy = train[S.TIMESTAMP].dt.dayofyear
    if lo < 1 or hi > 366:  # window wraps around new year
        mask = (doy >= (lo % 366 or 366)) | (doy <= (hi % 366))
    else:
        mask = doy.between(lo, hi)
    return train[mask]


def current_window(site_id: str, processed: pd.DataFrame) -> tuple[pd.DataFrame, str]:
    days = params()["monitoring"]["current_window_days"]
    recent_path = RECENT_DIR / f"{site_id}.parquet"
    if recent_path.exists():
        df, label = pd.read_parquet(recent_path), "recent_ingestion"
    else:
        df, label = processed[processed[S.SITE_ID] == site_id], "processed_test_split_fallback"
    end = df[S.TIMESTAMP].max()
    return df[df[S.TIMESTAMP] > end - pd.Timedelta(days=days)], label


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
                       window: tuple[int, int]) -> dict:
    lo, hi = window
    ts = daylight[S.TIMESTAMP]
    return {
        "split": f"train (timestamp <= split.train_end {params()['split']['train_end']})",
        "years": sorted(int(y) for y in ts.dt.year.unique()),
        "day_of_year": {"from": (lo - 1) % 365 + 1, "to": (hi - 1) % 365 + 1,
                        "from_md": _doy_label(lo), "to_md": _doy_label(hi),
                        "pad_days": params()["monitoring"]["current_window_days"]},
        "from": ts.min().isoformat() if len(ts) else None,
        "to": ts.max().isoformat() if len(ts) else None,
        "rows_total": len(all_rows),
        "rows_daylight": len(daylight),
        "rows_night_excluded": len(all_rows) - len(daylight),
        "source": _values(daylight, S.SOURCE),
        "is_simulated": _values(daylight, S.IS_SIMULATED),
    }


def describe_current(all_rows: pd.DataFrame, daylight: pd.DataFrame, label: str,
                     simulate_drift: bool) -> dict:
    ts = all_rows[S.TIMESTAMP]
    return {
        "window_days": params()["monitoring"]["current_window_days"],
        "from": ts.min().isoformat(),
        "to": ts.max().isoformat(),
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


def run_drift_report(reference: pd.DataFrame, current: pd.DataFrame, name: str) -> dict:
    """Run Evidently, save HTML + raw JSON to reports/monitoring/, return a stable summary dict."""
    from solarcast.monitoring import _evidently

    MONITORING_DIR.mkdir(parents=True, exist_ok=True)
    html = MONITORING_DIR / f"drift_{name}.html"
    result = _evidently.data_drift(reference[DRIFT_COLUMNS], current[DRIFT_COLUMNS], html)
    storage.maybe_upload(html, storage.key("monitoring", html.name))
    return result | {"report_html": _rel(html)}


def run_for_all_sites(simulate_drift: bool = False) -> dict:
    if not PROCESSED_FILE.exists():
        raise FileNotFoundError(f"{PROCESSED_FILE} missing - run ingestion (history) or dvc pull")
    processed = pd.read_parquet(PROCESSED_FILE)
    out = {"run_at": datetime.now(UTC).isoformat(timespec="seconds"),
           "simulated_drift": simulate_drift, "sites": {}}
    for site in simulated_sites():
        sid = site["site_id"]
        name = f"{sid}_demo" if simulate_drift else sid
        current_all, label = current_window(sid, processed)
        if simulate_drift:
            current_all = apply_demo_drift(current_all)
        current = _daylight(current_all)
        reference_all = seasonal_reference(processed[processed[S.SITE_ID] == sid], current)
        reference = _daylight(reference_all)
        summary = run_drift_report(reference, current, name)
        site_out = summary | {
            # flat keys kept for the dashboard contract and errors.should_retrain
            "reference_rows": len(reference),
            "current_rows": len(current),
            "current_from": current_all[S.TIMESTAMP].min().isoformat(),
            "current_to": current_all[S.TIMESTAMP].max().isoformat(),
            "current_source": label,
            "simulated_drift": simulate_drift,
            "reference": describe_reference(reference_all, reference, seasonal_window(current)),
            "current": describe_current(current_all, current, label, simulate_drift),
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
