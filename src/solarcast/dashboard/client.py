"""[Member 3] Dashboard helpers: build /predict requests, call the API, read report files.

No model code here: the dashboard only talks to the API (one inference pipeline, in the API).
Kept free of Streamlit so it can be unit-tested.
"""

from __future__ import annotations

import io
import json
import math
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import requests

LOCAL_TZ = "Asia/Karachi"
HISTORY_HOURS = 168
# Every column is required for every hour (D2 API contract, api/schemas.py).
HISTORY_COLUMNS = ["timestamp", "generation_kwh", "ghi_wm2", "gti_wm2", "temp_c",
                   "cloud_cover_pct", "rel_humidity_pct", "wind_speed_ms"]
REQUIRED_COLUMNS = HISTORY_COLUMNS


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
        "gti_wm2": [round(950 * s, 1) for s in sun],
        "temp_c": [round(18 + 8 * s, 1) for s in sun],
        "cloud_cover_pct": [10.0] * HISTORY_HOURS,
        "rel_humidity_pct": [55.0] * HISTORY_HOURS,
        "wind_speed_ms": [1.5] * HISTORY_HOURS,
    })


# Scale factor of Member 1's PV model, fitted to PVGIS over the training years
# (data/processed/metadata.json "pv_model_k"; that file is data and is not in the website image).
PV_MODEL_K = 0.9225


def fetch_live_weather(site: dict, attempts: int = 2) -> pd.DataFrame:
    """Open-Meteo's last 8 days + next 2 days for the site, the same query as Member 1's
    open_meteo.fetch_forecast, but with a short timeout and one quick retry: a visitor is
    waiting, so a slow or blocked connection must fail in seconds, not minutes (the pipeline's
    helper waits up to 120 s per try with 4 retries, fine for a nightly job)."""
    from solarcast.config import params
    from solarcast.data.ingest import open_meteo
    from solarcast.data.ingest._http import SourceError

    url = params()["sources"]["open_meteo_forecast_url"]
    query = open_meteo._base_query(site) | {"past_days": 8, "forecast_days": 2}
    problem = "no answer"
    for _ in range(attempts):
        try:
            r = requests.get(url, params=query, timeout=(5, 20),
                             headers={"User-Agent": "solarcast-mlops/0.1 (university project)"})
            if r.status_code == 200:
                return open_meteo._to_frame(r.json(), "open-meteo-forecast")
            problem = f"HTTP {r.status_code}"
        except (requests.RequestException, ValueError, SourceError) as e:
            problem = type(e).__name__
    raise ValueError(f"The weather service couldn't be reached right now ({problem}). "
                     "Please try again in a minute, or use the example week.")


def live_history(site: dict, capacity_kw: float, now: datetime | None = None
                 ) -> tuple[pd.DataFrame, dict]:
    """The last 7 days of real Lahore weather from Open-Meteo, with panel output ESTIMATED by
    Member 1's PV model for a system of `capacity_kw` - the same steps as the daily pipeline
    (solarcast.data.pipeline.daily_ingest): fetch -> clean -> PV model -> align.

    Returns (168 hourly rows ending at 23:00 Lahore time tonight, info). Hours after `now` have
    not happened yet, so their weather is Open-Meteo's forecast; info counts them.
    Raises ValueError if the weather service fails or the week has gaps.
    """
    from solarcast.data import preprocess
    from solarcast.data.ingest import pv_model

    start = forecast_day_start(now)
    me = {**site, "panel_capacity_kw": float(capacity_kw)}
    raw = fetch_live_weather(me)
    weather = preprocess.clean_weather(raw)
    weather = weather[weather["timestamp"] < start]
    gen = pv_model.estimate_generation(weather, me, PV_MODEL_K)
    rows = preprocess.align_weather_and_generation(
        weather, preprocess.clean_generation(gen, me["panel_capacity_kw"]), me)
    rows = rows.sort_values("timestamp").tail(HISTORY_HOURS).reset_index(drop=True)
    expected = pd.date_range(end=start - pd.Timedelta(hours=1), periods=HISTORY_HOURS,
                             freq="h", tz="UTC")
    if len(rows) < HISTORY_HOURS or not rows["timestamp"].reset_index(drop=True).equals(
            pd.Series(expected, name="timestamp")):
        raise ValueError("The latest weather has gaps, so it can't be used right now. "
                         "Please try again later or use the example week.")
    observed_until = pd.Timestamp(now or datetime.now(UTC)).tz_convert("UTC").floor("h")
    info = {"from": rows["timestamp"].min(), "to": rows["timestamp"].max(),
            "forecast_hours": int((rows["timestamp"] >= observed_until).sum())}
    return rows[HISTORY_COLUMNS], info


# Hourly snapshot of the live week for a 1 kW system, written by the "Live weather" GitHub
# workflow (scripts/publish_live_weather.py). The website reads it first: Open-Meteo rate-limits
# the shared outgoing addresses of free cloud hosts (HTTP 429), GitHub's runners are not blocked.
def live_key(site_id: str) -> str:
    return f"live/{site_id}_week.json"


def live_snapshot(site: dict, now: datetime | None = None) -> dict:
    """The live week for a 1 kW system, ready to store (output scales linearly with size)."""
    week, info = live_history(site, 1.0, now)
    rows = week.copy()
    rows["timestamp"] = rows["timestamp"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    fetched = pd.Timestamp(now or datetime.now(UTC)).tz_convert("UTC")
    return {"site_id": site["site_id"], "capacity_kw": 1.0,
            "fetched_at": f"{fetched:%Y-%m-%dT%H:%M:%SZ}",
            "forecast_hours": info["forecast_hours"],
            "source": f"Open-Meteo weather; generation estimated by the PV model (k={PV_MODEL_K})",
            "history": rows.to_dict(orient="records")}


def publish_live_snapshot(site: dict, now: datetime | None = None) -> str:
    """Store the snapshot in the team's DagsHub bucket; returns the object key."""
    from solarcast.data import storage

    if not storage.is_configured():
        raise RuntimeError("DAGSHUB_REPO_OWNER / DAGSHUB_REPO / DAGSHUB_TOKEN are not set")
    snap = live_snapshot(site, now)
    k = live_key(site["site_id"])
    storage.client().put_object(Bucket=storage.bucket(), Key=k, ContentType="application/json",
                                Body=json.dumps(snap).encode("utf-8"))
    return k


def fetch_shared_live_week(site_id: str) -> dict | None:
    """The newest snapshot from the bucket, or None (not configured, missing, any error)."""
    try:
        from solarcast.data import storage

        if not storage.is_configured():
            return None
        obj = storage.client().get_object(Bucket=storage.bucket(), Key=live_key(site_id))
        return json.loads(obj["Body"].read())
    except Exception:  # noqa: BLE001 - no snapshot just means "fetch it directly"
        return None


def snapshot_week(snap: dict | None, capacity_kw: float, now: datetime | None = None
                  ) -> tuple[pd.DataFrame, dict] | None:
    """The stored week scaled to `capacity_kw`, if it is for tomorrow's forecast; else None."""
    if not snap or len(snap.get("history", [])) != HISTORY_HOURS:
        return None
    week = pd.DataFrame(snap["history"])
    week["timestamp"] = pd.to_datetime(week["timestamp"], utc=True)
    if week["timestamp"].max() != forecast_day_start(now) - pd.Timedelta(hours=1):
        return None  # yesterday's snapshot: the workflow hasn't run since midnight
    week["generation_kwh"] = week["generation_kwh"] * capacity_kw / snap.get("capacity_kw", 1.0)
    info = {"from": week["timestamp"].min(), "to": week["timestamp"].max(),
            "forecast_hours": int(snap.get("forecast_hours", 0)),
            "fetched_at": pd.Timestamp(snap["fetched_at"])}
    return week[HISTORY_COLUMNS], info


def live_week(site: dict, capacity_kw: float, now: datetime | None = None
              ) -> tuple[pd.DataFrame, dict]:
    """Latest week: the hourly shared snapshot if it is current, else fetch it directly."""
    shared = snapshot_week(fetch_shared_live_week(site["site_id"]), capacity_kw, now)
    return shared if shared is not None else live_history(site, capacity_kw, now)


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
    return df[HISTORY_COLUMNS]


def build_request(site_id: str, capacity_kw: float, history: pd.DataFrame) -> dict:
    """Request body for POST /predict: site, forecast day + the 168 history hours (no future
    weather; the API checks they are consecutive and end at 23:00 Lahore time)."""
    hist = history[HISTORY_COLUMNS].copy()
    hist["timestamp"] = pd.to_datetime(hist["timestamp"], utc=True)
    # Forecast day = the Lahore calendar day that starts right after the last history hour.
    next_hour = hist["timestamp"].max() + pd.Timedelta(hours=1)
    forecast_date = next_hour.tz_convert(LOCAL_TZ).date().isoformat()
    records = json.loads(hist.to_json(orient="records", date_format="iso"))
    return {"site": {"site_id": site_id, "panel_capacity_kw": float(capacity_kw)},
            "forecast_date": forecast_date,
            "history": records}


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


# ---------------------------------------------------------------------------- plain-language text
def hour_label(ts: pd.Timestamp) -> str:
    """12-hour clock label for a local timestamp: '6 am', '12 pm', '3 pm'."""
    hour = ts.hour % 12 or 12
    return f"{hour} {'am' if ts.hour < 12 else 'pm'}"


def day_summary(fc: pd.DataFrame) -> dict:
    """Headline numbers for one forecast day, in words a homeowner understands.

    `window` is the stretch of hours that together make about 80 % of the day's expected energy
    (10 % cut from each end), so the page can say "most of it between 9 am and 3 pm".
    """
    p50 = fc["p50_kwh"].clip(lower=0)
    peak = fc.loc[p50.idxmax()]
    total = float(p50.sum())
    share = p50.cumsum() / total if total > 0 else p50 * 0
    inside = fc[(share >= 0.1) & (share.shift(fill_value=0) <= 0.9)]
    window = inside if len(inside) else fc
    end = window["local_time"].iloc[-1] + pd.Timedelta(hours=1)
    return {
        "day": fc["local_time"].iloc[0].strftime("%A %d %B %Y"),
        "total_kwh": total,
        "low_kwh": float(fc["p10_kwh"].clip(lower=0).sum()),
        "high_kwh": float(fc["p90_kwh"].clip(lower=0).sum()),
        "peak_hour": hour_label(peak["local_time"]),
        "peak_kwh": float(peak["p50_kwh"]),
        "window": (hour_label(window["local_time"].iloc[0]), hour_label(end)),
    }


def hourly_table(fc: pd.DataFrame) -> pd.DataFrame:
    """Hour-by-hour table with plain column names (also used for the CSV download)."""
    return pd.DataFrame({
        "Hour": [hour_label(t) for t in fc["local_time"]],
        "Expected (kWh)": fc["p50_kwh"].round(2),
        "Low estimate (kWh)": fc["p10_kwh"].round(2),
        "High estimate (kWh)": fc["p90_kwh"].round(2),
    })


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


MODEL_NAMES = {"tft": "SolarCast forecast model", "baselines": "Simple comparison method"}


def accuracy_summary(eval_report: dict | None) -> dict | None:
    """reports/eval.json -> average daylight error (kWh per hour, 10 kW system) per model, with
    friendly names, plus which one did better. None if the report is missing."""
    if not eval_report:
        return None
    models = {MODEL_NAMES.get(name, name): float(m["mae_kwh"])
              for name, m in eval_report.items() if isinstance(m, dict) and "mae_kwh" in m}
    if not models:
        return None
    return {"errors": models, "better": min(models, key=models.get),
            "served": MODEL_NAMES["tft"] if MODEL_NAMES["tft"] in models else None}


DRIFT_SHARE_THRESHOLD = 0.5  # params.yaml monitoring.drift_share_threshold (Member 1's rule)

# Plain names for the weather inputs the data check compares.
INPUT_NAMES = {"ghi_wm2": "sunshine", "gti_wm2": "sunshine on the panels",
               "temp_c": "temperature", "cloud_cover_pct": "cloud cover",
               "rel_humidity_pct": "humidity", "wind_speed_ms": "wind speed"}


def fetch_shared_monitoring() -> dict | None:
    """Member 1's newest data check from the team's DagsHub bucket (monitoring/latest.json).

    Needs DAGSHUB_REPO_OWNER, DAGSHUB_REPO and DAGSHUB_TOKEN in the environment (read access is
    enough). Returns None when they are missing or the download fails, so the page still works.
    """
    try:
        from solarcast.data import storage

        if not storage.is_configured():
            return None
        obj = storage.client().get_object(Bucket=storage.bucket(),
                                          Key=storage.key("monitoring", "latest.json"))
        return json.loads(obj["Body"].read())
    except Exception:  # noqa: BLE001 - any storage problem just means "no shared result"
        return None


def newest_report(*reports: dict | None) -> dict | None:
    """The report with the latest run_at (ISO strings in UTC sort correctly)."""
    found = [r for r in reports if r]
    return max(found, key=lambda r: str(r.get("run_at") or "")) if found else None


def _site_drifted(site: dict) -> bool:
    decision = site.get("decision") or {}
    if "drifted" in decision:
        return bool(decision["drifted"])
    return (site.get("drift_share") or 0) > DRIFT_SHARE_THRESHOLD


def monitoring_summary(latest: dict | None) -> dict | None:
    """reports/monitoring/latest.json (Member 1) -> the few fields the dashboard shows.

    A site counts as drifted only by Member 1's rule (more than half of its inputs drifted), not
    because a single input moved.
    """
    if not latest:
        return None
    drift_sites = (latest.get("drift") or {}).get("sites") or {}
    decision = latest.get("decision") or {}
    return {
        "run_at": latest.get("run_at"),
        "retrain": bool(decision.get("retrain")),
        "reasons": decision.get("reasons") or [],
        "training_status": (latest.get("training") or {}).get("status"),
        "sites": {sid: {"drifted": _site_drifted(s),
                        "drift_share": s.get("drift_share"),
                        "drifted_columns": s.get("drifted_columns") or [],
                        "current_from": s.get("current_from"),
                        "current_to": s.get("current_to"),
                        "simulated_drift": s.get("simulated_drift")}
                  for sid, s in drift_sites.items()},
        "errors": latest.get("errors"),
    }


def changed_inputs_text(mon: dict) -> str:
    """'wind speed' / 'wind speed and humidity': the inputs that moved, in plain words."""
    cols = sorted({c for s in mon["sites"].values() for c in s["drifted_columns"]})
    names = [INPUT_NAMES.get(c, c.replace("_", " ")) for c in cols]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]
