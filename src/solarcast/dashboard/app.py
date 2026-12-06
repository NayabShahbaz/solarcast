"""[Member 3] SolarCast website (Streamlit): tomorrow's rooftop solar forecast in plain language.

Every forecast comes from the API (POST /predict); the website never runs the model itself.
It also shows the served model version, how accurate the model was in testing
(reports/eval.json) and the latest data check (reports/monitoring/latest.json, Member 1).

Run locally:  API_URL=http://localhost:8000 streamlit run src/solarcast/dashboard/app.py
In Docker:    docker compose up --build   ->  http://localhost:8501
"""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from solarcast.config import REPORTS_DIR as DEFAULT_REPORTS_DIR
from solarcast.config import sites
from solarcast.dashboard import client

API_URL = os.getenv("API_URL", "http://localhost:8000").rstrip("/")
REPORTS_DIR = Path(os.getenv("REPORTS_DIR", str(DEFAULT_REPORTS_DIR)))
# The model was trained for one Lahore location; it scales to any system size (it forecasts per
# kW), so visitors only enter their system size.
SITE_ID = "lahore_pvgis_01"
LIVE = "Use the latest Lahore weather (updated daily)"
EXAMPLE, UPLOAD = "Use an example sunny week (quick demo)", "Upload my own readings"

st.set_page_config(page_title="SolarCast: tomorrow's solar forecast", layout="centered")


@st.cache_data(ttl=30, show_spinner=False)
def _status(api_url: str) -> tuple[dict | None, str | None]:
    """(model info, problem) - model info is None while the service is down or starting."""
    try:
        return client.api_get(api_url, "/model-info"), None
    except client.ApiError as e:
        return None, str(e)


@st.cache_data(ttl=900, show_spinner=False)
def _live_week(capacity_kw: float, hour: str) -> tuple:
    """Last 7 days of real Lahore weather with estimated output (the hourly snapshot from the
    team's bucket, else fetched directly); cached per hour and system size."""
    site = next(s for s in sites() if s["site_id"] == SITE_ID)
    return client.live_week(site, capacity_kw)


@st.cache_data(ttl=600, show_spinner=False)
def _shared_data_check() -> dict | None:
    """Member 1's newest data check from DagsHub, fetched at most every 10 minutes."""
    return client.fetch_shared_monitoring()


info, problem = _status(API_URL)
ready = info is not None

st.title("SolarCast")
st.write("See how much electricity your rooftop solar panels in **Lahore** are likely to make "
         "**tomorrow**, hour by hour.")
if ready:
    st.caption(f"Forecast service is online · forecast model version {info.get('model_version')}")
else:
    st.warning("The forecast service isn't available right now. It may still be starting up "
               "(this can take a minute). Please try again shortly.")
    if st.button("Check again"):
        _status.clear()
        st.rerun()

tab_fc, tab_acc, tab_check = st.tabs(["Tomorrow's forecast", "How accurate is it?",
                                      "System check"])

# ------------------------------------------------------------------ tomorrow's forecast
with tab_fc:
    st.subheader("1. Your solar system")
    capacity = st.number_input(
        "Size of your solar system (kW)", min_value=0.5, max_value=100.0, value=5.0, step=0.5,
        help="Usually printed on your installer's invoice or shown in your inverter's app "
             "(for example 5 kW).")

    st.subheader("2. Recent sunshine")
    choice = st.radio("The forecast starts from the past 7 days. Which week should it use?",
                      [LIVE, EXAMPLE, UPLOAD])
    if choice == LIVE:
        st.caption("Real weather for Lahore from Open-Meteo over the past 7 days. Your panels' "
                   "output in that week is **estimated** from the weather (the same method as "
                   "our daily data pipeline), because we don't have your own meter readings.")
    upload = None
    if choice == UPLOAD:
        upload = st.file_uploader("Your last 7 days of hourly readings",
                                  type=["csv", "parquet", "json"])
        with st.expander("What should the file contain?"):
            st.write("One row for every hour of the last 7 days (168 rows), ending at 11 pm "
                     "yesterday, with these columns:")
            st.write(", ".join(f"`{c}`" for c in client.HISTORY_COLUMNS))

    run = st.button("Show tomorrow's forecast", type="primary", use_container_width=True,
                    disabled=not ready)

    if run:
        try:
            if choice == UPLOAD:
                if upload is None:
                    raise ValueError("Please choose a file to upload first.")
                history = client.parse_history_upload(upload.name, upload.getvalue())
                source_note = f"Based on the readings in **{upload.name}**."
            elif choice == LIVE:
                with st.spinner("Getting the latest Lahore weather..."):
                    hour = pd.Timestamp.now(tz="UTC").floor("h").isoformat()
                    history, live = _live_week(float(capacity), hour)
                source_note = (
                    f"Based on real Lahore weather from {live['from'].tz_convert(client.LOCAL_TZ):%d %b} "
                    f"to {live['to'].tz_convert(client.LOCAL_TZ):%d %b} (Open-Meteo"
                    + (f", updated {live['fetched_at'].tz_convert(client.LOCAL_TZ):%I:%M %p}"
                       .replace(" 0", " ") if "fetched_at" in live else "")
                    + "). Panel output "
                    "for that week is estimated from the weather, not measured"
                    + (f"; the last {live['forecast_hours']} hours of tonight's weather are "
                       "Open-Meteo's forecast." if live["forecast_hours"] else "."))
            else:
                history = client.demo_history(capacity, client.forecast_day_start())
                source_note = ("This forecast starts from an **example** sunny week, not from "
                               "readings of a real home.")
            body = client.build_request(SITE_ID, capacity, history)
            with st.spinner("Working out tomorrow's forecast..."):
                resp = client.api_predict(API_URL, body)
            st.session_state["forecast"] = (resp, source_note, capacity)
        except ValueError as e:
            st.error(f"That file couldn't be used: {e}" if choice == UPLOAD else str(e))
        except client.ApiError as e:
            st.error("Sorry, the forecast couldn't be made right now. Please try again.")
            with st.expander("Details for the team"):
                st.code(str(e))

    if "forecast" in st.session_state:
        resp, source_note, f_cap = st.session_state["forecast"]
        fc = client.forecast_frame(resp)
        s = client.day_summary(fc)

        st.divider()
        st.subheader(f"Forecast for {s['day']}")
        st.success(f"Your {f_cap:g} kW system should make about **{s['total_kwh']:.0f} kWh** "
                   f"tomorrow, most of it between **{s['window'][0]}** and **{s['window'][1]}**.")
        c1, c2, c3 = st.columns(3)
        c1.metric("Expected tomorrow", f"{s['total_kwh']:.0f} kWh")
        c2.metric("Likely range", f"{s['low_kwh']:.0f}–{s['high_kwh']:.0f} kWh",
                  help="A cloudier day could be near the low end, a clearer day near the high "
                       "end. Each hour's real output should fall inside the shaded band about "
                       "8 times out of 10.")
        c3.metric("Sunniest hour", s["peak_hour"],
                  help=f"About {s['peak_kwh']:.1f} kWh expected in that hour.")

        fig = go.Figure()
        fig.add_trace(go.Scatter(x=fc["local_time"], y=fc["p90_kwh"], mode="lines",
                                 line={"width": 0}, showlegend=False, hoverinfo="skip"))
        fig.add_trace(go.Scatter(x=fc["local_time"], y=fc["p10_kwh"], name="Likely range",
                                 mode="lines", line={"width": 0}, fill="tonexty",
                                 fillcolor="rgba(255,152,0,0.25)", hoverinfo="skip"))
        fig.add_trace(go.Scatter(x=fc["local_time"], y=fc["p50_kwh"], name="Expected",
                                 mode="lines+markers", line={"color": "#e65100", "width": 3},
                                 hovertemplate="%{x|%-I %p}: about %{y:.1f} kWh<extra></extra>"))
        fig.update_layout(height=360, margin={"t": 10, "b": 10, "l": 10, "r": 10},
                          xaxis={"title": "Time of day (Lahore)", "tickformat": "%-I %p"},
                          yaxis={"title": "Electricity each hour (kWh)", "rangemode": "tozero"},
                          legend={"orientation": "h", "y": -0.25}, hovermode="x unified")
        st.plotly_chart(fig, use_container_width=True)
        st.caption(source_note)

        table = client.hourly_table(fc)
        with st.expander("See hour-by-hour numbers"):
            st.dataframe(table, hide_index=True, use_container_width=True)
        st.download_button("Download as a spreadsheet (CSV)", table.to_csv(index=False),
                           file_name=f"solarcast_forecast_{fc['local_time'].iloc[0]:%Y-%m-%d}.csv",
                           mime="text/csv")
        st.caption(f"Forecast model version {resp.get('model_version', '?')}.")

# ------------------------------------------------------------------ accuracy
with tab_acc:
    acc = client.accuracy_summary(client.read_json(REPORTS_DIR / "eval.json"))
    if acc is None:
        st.info("The accuracy results aren't available yet.")
    else:
        st.write("Before going live, the forecasts were checked against the second half of 2023, "
                 "a period the model never saw while learning.")
        if acc["served"]:
            st.metric("Average miss during daylight", f"{acc['errors'][acc['served']]:.2f} kWh "
                      "per hour", help="For a 10 kW system. Smaller is better.")
        st.write("How far off the forecasts were, on average, for each daylight hour "
                 "(10 kW system, smaller is better):")
        st.dataframe({"Method": list(acc["errors"]),
                      "Average miss (kWh per hour)": [round(v, 2) for v in acc["errors"].values()]},
                     hide_index=True, use_container_width=True)
        st.write(f"In this test, the **{acc['better'].lower()}** was slightly more accurate.")
        st.caption("Tested on simulated solar data for Lahore, not on readings from real homes.")

# ------------------------------------------------------------------ system check
with tab_check:
    st.write("**Forecast service:** " + ("online" if ready else "not available right now"))
    if ready:
        st.write(f"**Forecast model version:** {info.get('model_version')}")
    mon = client.monitoring_summary(client.newest_report(
        client.read_json(REPORTS_DIR / "monitoring" / "latest.json"), _shared_data_check()))
    if mon is None:
        st.info("The result of the daily data check isn't available right now.")
    else:
        when = (mon["run_at"] or "unknown").replace("T", " ")[:16]
        changed = any(s["drifted"] for s in mon["sites"].values())
        moved = client.changed_inputs_text(mon)
        st.write(f"**Last automatic data check:** {when} (UTC)")
        st.caption("Every day the system compares the latest weather with the same time of year "
                   "in the data the model learned from.")
        answer = "Yes" if changed else "No"
        if moved and not changed:
            verb = "were" if " and " in moved else "was"
            answer += f" (only {moved} {verb} a bit different, which is not enough to matter)"
        elif moved:
            answer += f" ({moved} changed)"
        st.write("**Has the incoming weather data changed unusually?** " + answer)
        st.write("**Does the model need retraining?** "
                 + ("Yes, an update was requested" if mon["retrain"] else "No"))
        with st.expander("Details for the team"):
            st.json({"training_status": mon["training_status"], "reasons": mon["reasons"],
                     "sites": mon["sites"], "errors": mon["errors"]})
