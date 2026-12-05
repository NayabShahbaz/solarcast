"""[Members 2 + 3] Request/response schemas for the forecasting API (D2 contract).

Matches what the trained TFT uses (src/solarcast/models/tft.py):
  - past 168 hours: generation (per kW) + six weather columns, all required for every hour
  - next 24 hours: calendar features only, derived from timestamps -> NO future weather in the request
  - site_id is a static category; the TFT was trained on REFERENCE_SITE_ID only, so the serving code
    should map other sites to it and scale the per-kW forecast by panel_capacity_kw
Value ranges follow docs/data_contract.md. Forecasts start at midnight Lahore time, like training.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd
from pydantic import BaseModel, Field, model_validator

LOCAL_TZ = "Asia/Karachi"
HISTORY_HOURS = 168
HORIZON_HOURS = 24
REFERENCE_SITE_ID = "lahore_pvgis_01"  # the only site_id the trained TFT has seen
CAPACITY_MARGIN = 1.1  # generation_kwh <= 1.1 x panel capacity (data contract)


class HourlyRecord(BaseModel):
    """One past hour. `timestamp` is the UTC (or offset-aware) start of the hour."""

    timestamp: datetime
    generation_kwh: float = Field(ge=0, description="Energy produced during the hour, kWh")
    ghi_wm2: float = Field(ge=0, le=1400, description="Global horizontal irradiance, W/m2")
    gti_wm2: float = Field(ge=0, le=1500, description="Tilted (panel-plane) irradiance, W/m2")
    temp_c: float = Field(ge=-10, le=55)
    cloud_cover_pct: float = Field(ge=0, le=100)
    rel_humidity_pct: float = Field(ge=0, le=100)
    wind_speed_ms: float = Field(ge=0, le=60, description="Wind at 10 m, m/s")


class Site(BaseModel):
    site_id: str = Field(min_length=1)
    panel_capacity_kw: float = Field(gt=0, le=1000)
    is_simulated: bool | None = Field(
        default=None,
        description="Whether the history's generation is simulated (PVGIS / pv_model) rather than "
        "measured. If omitted, taken from configs/sites.yaml; unknown sites count as simulated.",
    )


class PredictRequest(BaseModel):
    site: Site
    history: list[HourlyRecord] = Field(
        min_length=HISTORY_HOURS, max_length=HISTORY_HOURS,
        description="Exactly 168 consecutive hours, ending 23:00 Lahore time (forecast day - 1)",
    )

    @model_validator(mode="after")
    def _check_history(self) -> PredictRequest:
        ts = pd.DatetimeIndex([r.timestamp for r in self.history])
        if ts.tz is None:
            raise ValueError("history timestamps must include a timezone (UTC recommended)")
        ts = ts.tz_convert("UTC")
        if (ts.minute != 0).any() or (ts.second != 0).any():
            raise ValueError("history timestamps must be on the hour (start of each hour)")
        steps = ts[1:] - ts[:-1]
        if not (steps == pd.Timedelta(hours=1)).all():
            raise ValueError("history must be 168 consecutive hours, in order, with no gaps")
        start = forecast_start(ts[-1])
        if start.tz_convert(LOCAL_TZ).hour != 0:
            raise ValueError("history must end at 23:00 Lahore time so the forecast starts at "
                             f"local midnight (last hour given: {ts[-1].tz_convert(LOCAL_TZ)})")
        limit = CAPACITY_MARGIN * self.site.panel_capacity_kw
        if any(r.generation_kwh > limit for r in self.history):
            raise ValueError(f"generation_kwh above {CAPACITY_MARGIN} x panel_capacity_kw "
                             f"({limit:g} kWh) - check the capacity or the units")
        return self


class HourlyForecast(BaseModel):
    timestamp: datetime
    p10_kwh: float
    p50_kwh: float
    p90_kwh: float


class PredictResponse(BaseModel):
    site_id: str
    model_version: str
    simulated: bool = Field(
        description="True when the input generation history is simulated, so the forecast must "
        "not be presented as measured household output",
    )
    forecasts: list[HourlyForecast]


# ----------------------------------------------------------------------------- helpers
def forecast_start(last_history_hour: datetime | pd.Timestamp) -> pd.Timestamp:
    """First forecast hour (UTC): the hour after the last history row."""
    return pd.Timestamp(last_history_hour).tz_convert("UTC") + pd.Timedelta(hours=1)


def forecast_timestamps(req: PredictRequest) -> list[datetime]:
    """The 24 UTC timestamps the response must cover."""
    start = forecast_start(req.history[-1].timestamp)
    return [(start + timedelta(hours=i)).to_pydatetime() for i in range(HORIZON_HOURS)]


def is_simulated(site: Site) -> bool:
    """Explicit flag if given, else configs/sites.yaml; unknown sites are treated as simulated."""
    if site.is_simulated is not None:
        return site.is_simulated
    from solarcast.config import sites

    known = {s["site_id"]: bool(s.get("is_simulated", True)) for s in sites()}
    return known.get(site.site_id, True)
