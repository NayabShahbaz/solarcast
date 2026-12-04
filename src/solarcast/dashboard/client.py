"""[Member 3] Dashboard helpers: build /predict requests, call the API, read report files.

No model code here: the dashboard only talks to the API (one inference pipeline, in the API).
Kept free of Streamlit so it can be unit-tested.
"""

from __future__ import annotations

import io
import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import requests

LOCAL_TZ = "Asia/Karachi"
HISTORY_HOURS = 168
HISTORY_COLUMNS = ["timestamp", "generation_kwh", "ghi_wm2", "temp_c", "cloud_cover_pct",
                   "rel_humidity_pct", "wind_speed_ms"]
REQUIRED_COLUMNS = ["timestamp", "generation_kwh", "ghi_wm2", "temp_c", "cloud_cover_pct"]


class ApiError(RuntimeError):
    """The API could not be reached or rejected the request."""


# ---------------------------------------------------------------------------- sites
def site_capacity_kw(site: dict) -> float:
    """Current capacity: the last entry of capacity_history if present, else panel_capacity_kw."""
    history = site.get("capacity_history") or []
    if history:
        return float(history[-1]["panel_capacity_kw"])
    return float(site.get("panel_capacity_kw") or 1.0)


def forecast_day_start(now: datetime | None = None) -> pd.Timestamp:
    """Next local midnight (forecasts start at midnight Lahore time), in UTC."""
    now_local = pd.Timestamp(now or datetime.now(UTC)).tz_convert(LOCAL_TZ)
    return (now_local.normalize() + pd.Timedelta(days=1)).tz_convert("UTC")


# ---------------------------------------------------------------------------- history
def demo_history(capacity_kw: float, forecast_start: pd.Timestamp) -> pd.DataFrame:
    """SYNTHETIC 7-day history ending at forecast_start: a smooth clear-sky curve, for demos only.

    Used until a real history file (Member 1) is provided. Always labelled as synthetic in the UI.
    """
    idx = pd.date_range(end=forecast_start - pd.Timedelta(hours=1), periods=HISTORY_HOURS,
                        freq="h", tz="UTC")
    local_hour = idx.tz_convert(LOCAL_TZ).hour
    sun = [max(0.0, math.sin(math.pi * (h - 6) / 12)) for h in local_hour]
    return pd.DataFrame({
        "timestamp": idx,
        "generation_kwh": [round(0.75 * capacity_kw * s, 3) for s in sun],
        "ghi_wm2": [round(850 * s, 1) for s in sun],
        "temp_c": [round(18 + 8 * s, 1) for s in sun],
        "cloud_cover_pct": [10.0] * HISTORY_HOURS,
        "rel_humidity_pct": [55.0] * HISTORY_HOURS,
        "wind_speed_ms": [1.5] * HISTORY_HOURS,
    })


def parse_history_upload(name: str, data: bytes) -> pd.DataFrame:
    """Read an uploaded CSV / Parquet / JSON history (or a full request JSON with "history")."""
    if name.lower().endswith(".csv"):
        df = pd.read_csv(io.BytesIO(data))
    elif name.lower().endswith(".parquet"):
        df = pd.read_parquet(io.BytesIO(data))
    else:
        payload = json.loads(data)
        df = pd.DataFrame(payload["history"] if isinstance(payload, dict) else payload)
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"history is missing columns: {', '.join(missing)}")
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").tail(HISTORY_HOURS).reset_index(drop=True)
    if len(df) < HISTORY_HOURS:
        raise ValueError(f"need {HISTORY_HOURS} hourly rows, got {len(df)}")
    return df[[c for c in HISTORY_COLUMNS if c in df.columns]]


def build_request(site_id: str, capacity_kw: float, history: pd.DataFrame) -> dict:
    """Request body for POST /predict.

    `future_weather` is sent only because the current API schema still requires it; the agreed
    D2 contract keeps future weather OUT of the model, so these rows carry no information
    (timestamps of the forecast day, zero weather). Drop it once api/schemas.py removes the field.
    """
    hist = history.copy()
    hist["timestamp"] = pd.to_datetime(hist["timestamp"], utc=True)
    start = hist["timestamp"].max() + pd.Timedelta(hours=1)
    records = json.loads(hist.to_json(orient="records", date_format="iso"))
    future = [{"timestamp": (start + timedelta(hours=i)).isoformat(), "ghi_wm2": 0.0,
               "temp_c": 0.0, "cloud_cover_pct": 0.0} for i in range(24)]
    return {"site": {"site_id": site_id, "panel_capacity_kw": float(capacity_kw)},
            "history": records, "future_weather": future}


# ---------------------------------------------------------------------------- API
def api_get(api_url: str, path: str, timeout: float = 5) -> dict:
    try:
        r = requests.get(f"{api_url}{path}", timeout=timeout)
        r.raise_for_status()
        return r.json()
    except requests.RequestException as e:
        raise ApiError(f"GET {path} failed: {e}") from e


def api_predict(api_url: str, body: dict, timeout: float = 60) -> dict:
    try:
        r = requests.post(f"{api_url}/predict", json=body, timeout=timeout)
    except requests.RequestException as e:
        raise ApiError(f"API not reachable at {api_url}: {e}") from e
    if r.status_code != 200:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        raise ApiError(f"/predict returned {r.status_code}: {detail}")
    return r.json()


def forecast_frame(response: dict) -> pd.DataFrame:
    """API response -> DataFrame with UTC and local timestamps, p10/p50/p90 in kWh."""
    df = pd.DataFrame(response["forecasts"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df["local_time"] = df["timestamp"].dt.tz_convert(LOCAL_TZ)
    return df


# ---------------------------------------------------------------------------- reports
def read_json(path: Path) -> dict | None:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def eval_table(eval_report: dict | None) -> pd.DataFrame | None:
    """reports/eval.json (Member 2) -> one row per model with test daylight MAE / RMSE."""
    if not eval_report:
        return None
    rows = [{"model": name, "test daylight MAE (kWh)": m.get("mae_kwh"),
             "test daylight RMSE (kWh)": m.get("rmse_kwh")}
            for name, m in eval_report.items() if isinstance(m, dict) and "mae_kwh" in m]
    return pd.DataFrame(rows) if rows else None


def monitoring_summary(latest: dict | None) -> dict | None:
    """reports/monitoring/latest.json (Member 1) -> the few fields the dashboard shows."""
    if not latest:
        return None
    drift_sites = (latest.get("drift") or {}).get("sites") or {}
    decision = latest.get("decision") or {}
    return {
        "run_at": latest.get("run_at"),
        "retrain": bool(decision.get("retrain")),
        "reasons": decision.get("reasons") or [],
        "training_status": (latest.get("training") or {}).get("status"),
        "sites": {sid: {"drift_share": s.get("drift_share"),
                        "drifted_columns": s.get("drifted_columns") or [],
                        "current_from": s.get("current_from"),
                        "current_to": s.get("current_to"),
                        "simulated_drift": s.get("simulated_drift")}
                  for sid, s in drift_sites.items()},
        "errors": latest.get("errors"),
    }
