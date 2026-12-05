"""[Member 3] Streamlit dashboard: next-day forecast with p10-p90 band from the API, the served
model version, model evaluation (reports/eval.json) and the latest monitoring run
(reports/monitoring/latest.json, Member 1).

Run locally:  API_URL=http://localhost:8000 streamlit run src/solarcast/dashboard/app.py
In Docker:    docker compose up --build   ->  http://localhost:8501

The dashboard never runs the model itself: every forecast comes from POST /predict.
"""

from __future__ import annotations

import os
from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

from solarcast.config import REPORTS_DIR as DEFAULT_REPORTS_DIR
from solarcast.config import sites
from solarcast.dashboard import client

API_URL = os.getenv("API_URL", "http://localhost:8000").rstrip("/")
REPORTS_DIR = Path(os.getenv("REPORTS_DIR", str(DEFAULT_REPORTS_DIR)))

st.set_page_config(page_title="SolarCast", page_icon="☀️", layout="wide")
st.title("☀️ SolarCast: next-day rooftop solar forecast (Lahore)")
st.caption("Hourly generation for tomorrow (midnight to midnight, Lahore time) with an "
           "uncertainty band. Forecasts come from the SolarCast API.")


# ------------------------------------------------------------------ API status (sidebar)
@st.cache_data(ttl=30, show_spinner=False)
def _status(api_url: str) -> tuple[dict | None, dict | None, str | None]:
    try:
        return client.api_get(api_url, "/health"), client.api_get(api_url, "/model-info"), None
    except client.ApiError as e:
        return None, None, str(e)


health, model_info, api_err = _status(API_URL)
with st.sidebar:
    st.subheader("Service")
    if api_err:
        st.error(f"API unreachable at {API_URL}")
        st.caption(api_err)
    else:
        st.success(f"API {health.get('status', '?')} · {API_URL}")
        st.write(f"**Model:** `{model_info.get('model_name')}`")
        st.write(f"**Version:** `{model_info.get('model_version')}`")
    if st.button("Refresh status"):
        _status.clear()
        st.rerun()

    st.divider()
    st.subheader("Site")
    site_list = sites()
    site_ids = [s["site_id"] for s in site_list]
    site_id = st.selectbox("Site", site_ids)
    site = next(s for s in site_list if s["site_id"] == site_id)
    capacity = st.number_input("Panel capacity (kW)", min_value=0.1, max_value=1000.0,
                               value=client.site_capacity_kw(site), step=0.1)
    if site.get("is_simulated"):
        st.caption("Simulated (PVGIS) reference site, not a measured household.")

    st.subheader("History (last 7 days)")
    source = st.radio("Source", ["Demo history (synthetic)", "Upload file"],
                      help="The API needs the last 168 hourly rows of generation and weather.")
    upload = None
    if source == "Upload file":
        upload = st.file_uploader("CSV, Parquet or JSON (history rows, or a full request)",
                                  type=["csv", "parquet", "json"])
    run = st.button("Get forecast", type="primary", use_container_width=True)


# ------------------------------------------------------------------ forecast
tab_fc, tab_model, tab_mon = st.tabs(["Forecast", "Model evaluation", "Monitoring"])

with tab_fc:
    if run:
        try:
            if source == "Upload file":
                if upload is None:
                    raise ValueError("choose a history file first")
                history = client.parse_history_upload(upload.name, upload.getvalue())
                history_label = f"uploaded file `{upload.name}`"
            else:
                history = client.demo_history(capacity, client.forecast_day_start())
                history_label = "SYNTHETIC demo history (clear-sky curve), not measured data"
            body = client.build_request(site_id, capacity, history)
            with st.spinner("Asking the API for a forecast..."):
                resp = client.api_predict(API_URL, body)
            st.session_state["forecast"] = (resp, history, history_label, site_id, capacity)
        except (ValueError, client.ApiError) as e:
            st.error(str(e))

    if "forecast" not in st.session_state:
        st.info("Pick a site and a history source in the sidebar, then press **Get forecast**.")
    else:
        resp, history, history_label, f_site, f_cap = st.session_state["forecast"]
        fc = client.forecast_frame(resp)
        version = resp.get("model_version", "?")
        if str(version).startswith("placeholder"):
            st.warning("The API is serving a **placeholder** model (all zeros) until the "
                       "trained TFT is connected.")
        if (resp.get("provenance") or {}).get("history_is_simulated") is not False:
            st.info("Based on **simulated** generation history: this is not measured household "
                    "output.")
        day = fc["local_time"].iloc[0].strftime("%a %d %b %Y")
        peak = fc.loc[fc["p50_kwh"].idxmax()]

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Expected total (p50)", f"{fc['p50_kwh'].sum():.1f} kWh")
        c2.metric("Likely range (p10-p90)",
                  f"{fc['p10_kwh'].sum():.1f}-{fc['p90_kwh'].sum():.1f} kWh")
        c3.metric("Peak hour", peak["local_time"].strftime("%H:%M"), f"{peak['p50_kwh']:.2f} kWh",
                  delta_color="off")
        c4.metric("Model version", str(version))

        hist_local = history.assign(local_time=history["timestamp"].dt.tz_convert(client.LOCAL_TZ))
        hist_tail = hist_local.tail(48)
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=hist_tail["local_time"], y=hist_tail["generation_kwh"],
                                 name="History (input)", mode="lines",
                                 line={"color": "#9e9e9e", "dash": "dot"}))
        fig.add_trace(go.Scatter(x=fc["local_time"], y=fc["p90_kwh"], name="p90",
                                 mode="lines", line={"width": 0}, showlegend=False,
                                 hovertemplate="p90 %{y:.2f} kWh<extra></extra>"))
        fig.add_trace(go.Scatter(x=fc["local_time"], y=fc["p10_kwh"], name="p10-p90 band",
                                 mode="lines", line={"width": 0}, fill="tonexty",
                                 fillcolor="rgba(255,152,0,0.25)",
                                 hovertemplate="p10 %{y:.2f} kWh<extra></extra>"))
        fig.add_trace(go.Scatter(x=fc["local_time"], y=fc["p50_kwh"], name="Forecast (p50)",
                                 mode="lines+markers", line={"color": "#e65100", "width": 3},
                                 hovertemplate="%{x|%H:%M}  p50 %{y:.2f} kWh<extra></extra>"))
        fig.update_layout(height=420, margin={"t": 30, "b": 10, "l": 10, "r": 10},
                          xaxis_title="Lahore time", yaxis_title="kWh per hour",
                          legend={"orientation": "h", "y": -0.2}, hovermode="x unified")
        st.subheader(f"Forecast for {day} · {f_site} · {f_cap:g} kW")
        st.plotly_chart(fig, use_container_width=True)
        st.caption(f"Input history: {history_label}.")

        with st.expander("Hourly values"):
            st.dataframe(
                fc.assign(hour=fc["local_time"].dt.strftime("%H:%M"))[
                    ["hour", "p10_kwh", "p50_kwh", "p90_kwh"]].round(3),
                hide_index=True, use_container_width=True)


# ------------------------------------------------------------------ model evaluation
with tab_model:
    table = client.eval_table(client.read_json(REPORTS_DIR / "eval.json"))
    if table is None:
        st.info("No evaluation report found (`reports/eval.json`, written by `dvc repro`).")
    else:
        st.write("Test split (2023 H2), daylight hours, from `reports/eval.json`:")
        st.dataframe(table.round(4), hide_index=True, use_container_width=True)
        st.caption("Results on simulated PVGIS generation, not measured household output.")


# ------------------------------------------------------------------ monitoring
with tab_mon:
    mon = client.monitoring_summary(client.read_json(REPORTS_DIR / "monitoring" / "latest.json"))
    if mon is None:
        st.info("No monitoring run yet (`reports/monitoring/latest.json`, written by Member 1's "
                "retraining flow).")
    else:
        c1, c2, c3 = st.columns(3)
        c1.metric("Last monitoring run", (mon["run_at"] or "?").replace("T", " "))
        c2.metric("Retraining triggered", "Yes" if mon["retrain"] else "No")
        c3.metric("Training status", mon["training_status"] or "-")
        if mon["reasons"]:
            st.write("**Reasons:** " + "; ".join(map(str, mon["reasons"])))
        for sid, s in mon["sites"].items():
            label = " (controlled drift demo)" if s["simulated_drift"] else ""
            st.write(f"**{sid}**{label}: drift share {s['drift_share']}, drifted columns: "
                     f"{', '.join(s['drifted_columns']) or 'none'} "
                     f"({s['current_from']} to {s['current_to']})")
        if mon["errors"]:
            with st.expander("Forecast errors"):
                st.json(mon["errors"])
