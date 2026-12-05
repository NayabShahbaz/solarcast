"""Validated request and response schemas for SolarCast."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)


class HourlyRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    timestamp: AwareDatetime
    generation_kwh: float = Field(ge=0)
    ghi_wm2: float = Field(ge=0, le=1400)
    gti_wm2: float = Field(ge=0, le=1500)
    temp_c: float = Field(ge=-10, le=55)
    cloud_cover_pct: float = Field(ge=0, le=100)
    rel_humidity_pct: float = Field(ge=0, le=100)
    wind_speed_ms: float = Field(ge=0, le=60)

    # Preserve Member 1's data labels.
    source: str | None = None
    is_simulated: bool | None = None
    is_imputed: bool | None = None


class Site(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    site_id: str = Field(
        min_length=1,
        max_length=80,
        pattern=r"^[A-Za-z0-9_-]+$",
    )
    panel_capacity_kw: float = Field(gt=0)


class PredictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site: Site
    forecast_date: date
    history: list[HourlyRecord] = Field(
        min_length=168,
        max_length=168,
        description="168 hourly records immediately before forecast day",
    )
    provenance: dict | None = None

    @model_validator(mode="after")
    def check_history(self):
        start = datetime.combine(
            self.forecast_date,
            time.min,
            tzinfo=ZoneInfo("Asia/Karachi"),
        ).astimezone(timezone.utc)  # noqa: UP017

        expected = [
            start - timedelta(hours=168) + timedelta(hours=i)
            for i in range(168)
        ]
        actual = sorted(
            row.timestamp.astimezone(timezone.utc)  # noqa: UP017
            for row in self.history
        )

        if actual != expected:
            raise ValueError(
                "History must contain 168 unique, contiguous hourly "
                "timestamps immediately before midnight Lahore time "
                "on forecast_date."
            )

        maximum = 1.1 * self.site.panel_capacity_kw
        if any(row.generation_kwh > maximum for row in self.history):
            raise ValueError(
                "Historical generation exceeds the capacity limit."
            )

        return self


class HourlyForecast(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    timestamp: AwareDatetime
    p10_kwh: float = Field(ge=0)
    p50_kwh: float = Field(ge=0)
    p90_kwh: float = Field(ge=0)

    @model_validator(mode="after")
    def check_quantiles(self):
        if not self.p10_kwh <= self.p50_kwh <= self.p90_kwh:
            raise ValueError("Forecast quantiles must be ordered.")
        return self


class PredictResponse(BaseModel):
    site_id: str
    model_version: str
    forecasts: list[HourlyForecast] = Field(
        min_length=24,
        max_length=24,
    )
    provenance: dict | None = None