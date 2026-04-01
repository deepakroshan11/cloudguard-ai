import os
import sys
import time
from datetime import datetime, timedelta

import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
import streamlit as st

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import (
    METRICS_CSV, ANOMALY_LOG, HEALING_LOG,
    EC2_INSTANCE_ID, HEALING_SCORE_THRESHOLD
)

# ── Page config ───────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="CloudGuard AI",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Custom CSS ────────────────────────────────────────────────────────────────
st.markdown("""
<style>
  .metric-card { background:#1e1e2e; border-radius:12px; padding:20px; text-align:center; }
  .alert-badge { background:#ff4b4b; color:white; border-radius:6px; padding:4px 10px; font-size:13px; }
  .ok-badge    { background:#21c55d; color:white; border-radius:6px; padding:4px 10px; font-size:13px; }
</style>
""", unsafe_allow_html=True)


# ── Data loaders ──────────────────────────────────────────────────────────────
@st.cache_data(ttl=60)   # refresh cache every 60 seconds
def load_metrics() -> pd.DataFrame:
    if not os.path.isfile(METRICS_CSV):
        return pd.DataFrame()
    df = pd.read_csv(METRICS_CSV, parse_dates=["timestamp"])
    return df.sort_values("timestamp").tail(500)

@st.cache_data(ttl=60)
def load_anomalies() -> pd.DataFrame:
    if not os.path.isfile(ANOMALY_LOG):
        return pd.DataFrame()
    return pd.read_csv(ANOMALY_LOG, parse_dates=["timestamp"])

@st.cache_data(ttl=60)
def load_healing() -> pd.DataFrame:
    if not os.path.isfile(HEALING_LOG):
        return pd.DataFrame()
    return pd.read_csv(HEALING_LOG, parse_dates=["triggered_at"])


# ── Sidebar ───────────────────────────────────────────────────────────────────
with st.sidebar:
    st.image("https://via.placeholder.com/200x60?text=CloudGuard+AI", use_column_width=True)
    st.markdown(f"**Instance:** `{EC2_INSTANCE_ID}`")
    st.markdown(f"**Score threshold:** `{HEALING_SCORE_THRESHOLD}`")
    st.divider()

    auto_refresh = st.toggle("Auto-refresh (60s)", value=True)
    time_window  = st.selectbox("Time window", ["Last 30 min", "Last 1 hour", "Last 6 hours", "All"])
    st.divider()
    st.caption("CloudGuard AI v1.0")

if auto_refresh:
    st.empty()   # placeholder for auto-rerun
    time.sleep(0.1)


# ── Load data ─────────────────────────────────────────────────────────────────
df_metrics  = load_metrics()
df_anomalies = load_anomalies()
df_healing  = load_healing()

# Apply time window filter
window_map = {
    "Last 30 min":  timedelta(minutes=30),
    "Last 1 hour":  timedelta(hours=1),
    "Last 6 hours": timedelta(hours=6),
    "All":          None,
}
window = window_map[time_window]
if window and not df_metrics.empty:
    cutoff      = df_metrics["timestamp"].max() - window
    df_metrics  = df_metrics[df_metrics["timestamp"] >= cutoff]
    if not df_anomalies.empty and "timestamp" in df_anomalies.columns:
        df_anomalies = df_anomalies[df_anomalies["timestamp"] >= cutoff]


# ── Header ────────────────────────────────────────────────────────────────────
st.title("🛡️ CloudGuard AI — Monitoring Dashboard")
st.caption(f"Last updated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
st.divider()


# ── KPI Cards ─────────────────────────────────────────────────────────────────
col1, col2, col3, col4, col5 = st.columns(5)

if not df_metrics.empty:
    latest = df_metrics.iloc[-1]
    cpu    = latest.get("CPUUtilization",  0)
    mem    = latest.get("MemoryUtilization", 0)
    conn   = latest.get("ConnectionCount",  0)
    load   = latest.get("LoadAverage1m",    0)

    col1.metric("CPU Utilization",  f"{cpu:.1f}%",  delta=None)
    col2.metric("Memory Usage",     f"{mem:.1f}%",  delta=None)
    col3.metric("Connections",      f"{conn:.0f}",  delta=None)
    col4.metric("Load Avg (1m)",    f"{load:.2f}",  delta=None)

total_anomalies = len(df_anomalies) if not df_anomalies.empty else 0
col5.metric("Anomalies Detected", total_anomalies)


# ── System health status ──────────────────────────────────────────────────────
st.divider()
if not df_anomalies.empty:
    recent_cutoff = datetime.now() - timedelta(minutes=10)
    if "timestamp" in df_anomalies.columns:
        recent = df_anomalies[df_anomalies["timestamp"] >= pd.Timestamp(recent_cutoff)]
    else:
        recent = pd.DataFrame()

    if not recent.empty:
        st.markdown("### ⚠️ System Status: <span class='alert-badge'>ANOMALY DETECTED</span>", unsafe_allow_html=True)
    else:
        st.markdown("### ✅ System Status: <span class='ok-badge'>HEALTHY</span>", unsafe_allow_html=True)
else:
    st.markdown("### ✅ System Status: <span class='ok-badge'>HEALTHY</span>", unsafe_allow_html=True)


# ── Charts ────────────────────────────────────────────────────────────────────
if not df_metrics.empty:
    tab1, tab2, tab3, tab4 = st.tabs(["📊 Metrics", "🚨 Anomalies", "🔧 Healing Events", "📋 Raw Logs"])

    # ── Tab 1: Metrics charts ─────────────────────────────────────────────────
    with tab1:
        st.subheader("CPU & Memory Over Time")
        fig_cpu_mem = go.Figure()
        fig_cpu_mem.add_trace(go.Scatter(
            x=df_metrics["timestamp"], y=df_metrics["CPUUtilization"],
            name="CPU %", line=dict(color="#6366f1", width=2),
        ))
        fig_cpu_mem.add_trace(go.Scatter(
            x=df_metrics["timestamp"], y=df_metrics["MemoryUtilization"],
            name="Memory %", line=dict(color="#f59e0b", width=2),
        ))

        # Overlay anomaly markers
        if not df_anomalies.empty and "timestamp" in df_anomalies.columns:
            fig_cpu_mem.add_trace(go.Scatter(
                x=df_anomalies["timestamp"],
                y=df_anomalies.get("CPUUtilization", pd.Series()),
                mode="markers",
                name="Anomaly",
                marker=dict(color="red", size=10, symbol="x"),
            ))

        fig_cpu_mem.update_layout(
            height=350, template="plotly_dark",
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
            margin=dict(l=0, r=0, t=30, b=0),
        )
        st.plotly_chart(fig_cpu_mem, use_container_width=True)

        col_a, col_b = st.columns(2)

        with col_a:
            st.subheader("Network I/O (MB)")
            fig_net = go.Figure()
            fig_net.add_trace(go.Scatter(
                x=df_metrics["timestamp"], y=df_metrics.get("NetworkInMB"),
                name="Network In", fill="tozeroy", line=dict(color="#10b981"),
            ))
            fig_net.add_trace(go.Scatter(
                x=df_metrics["timestamp"], y=df_metrics.get("NetworkOutMB"),
                name="Network Out", fill="tozeroy", line=dict(color="#3b82f6"),
            ))
            fig_net.update_layout(height=280, template="plotly_dark", margin=dict(l=0,r=0,t=30,b=0))
            st.plotly_chart(fig_net, use_container_width=True)

        with col_b:
            st.subheader("Connections & Processes")
            fig_conn = go.Figure()
            fig_conn.add_trace(go.Scatter(
                x=df_metrics["timestamp"], y=df_metrics.get("ConnectionCount"),
                name="Connections", line=dict(color="#f43f5e"),
            ))
            fig_conn.add_trace(go.Scatter(
                x=df_metrics["timestamp"], y=df_metrics.get("ProcessCount"),
                name="Processes", line=dict(color="#a78bfa"), yaxis="y2",
            ))
            fig_conn.update_layout(
                height=280, template="plotly_dark",
                yaxis2=dict(overlaying="y", side="right"),
                margin=dict(l=0,r=0,t=30,b=0),
            )
            st.plotly_chart(fig_conn, use_container_width=True)

    # ── Tab 2: Anomaly timeline ───────────────────────────────────────────────
    with tab2:
        if df_anomalies.empty:
            st.info("No anomalies detected yet. The system is healthy! 🎉")
        else:
            st.subheader("Anomaly Score Over Time")
            fig_score = go.Figure()
            fig_score.add_trace(go.Scatter(
                x=df_anomalies["timestamp"],
                y=df_anomalies["anomaly_score"],
                mode="lines+markers",
                name="Anomaly Score",
                line=dict(color="#ef4444"),
                marker=dict(size=7),
            ))
            fig_score.add_hline(
                y=HEALING_SCORE_THRESHOLD,
                line_dash="dash",
                line_color="orange",
                annotation_text="Healing Threshold",
            )
            fig_score.update_layout(
                height=320, template="plotly_dark",
                margin=dict(l=0,r=0,t=30,b=0),
            )
            st.plotly_chart(fig_score, use_container_width=True)

            st.subheader(f"All Anomaly Events ({len(df_anomalies)} total)")
            display_cols = ["timestamp", "anomaly_score", "CPUUtilization",
                            "MemoryUtilization", "ConnectionCount", "LoadAverage1m"]
            show_cols = [c for c in display_cols if c in df_anomalies.columns]
            st.dataframe(
                df_anomalies[show_cols].sort_values("timestamp", ascending=False).head(50),
                use_container_width=True,
            )

    # ── Tab 3: Healing events ─────────────────────────────────────────────────
    with tab3:
        if df_healing.empty:
            st.info("No self-healing events recorded yet.")
        else:
            st.subheader(f"Self-Healing History ({len(df_healing)} events)")
            st.dataframe(df_healing.sort_values("triggered_at", ascending=False), use_container_width=True)

            # Healing frequency bar chart
            if "triggered_at" in df_healing.columns:
                df_healing["date"] = df_healing["triggered_at"].dt.date
                freq = df_healing.groupby("date").size().reset_index(name="count")
                fig_heal = px.bar(freq, x="date", y="count", title="Healing Events Per Day",
                                  color_discrete_sequence=["#f59e0b"], template="plotly_dark")
                st.plotly_chart(fig_heal, use_container_width=True)

    # ── Tab 4: Raw logs ────────────────────────────────────────────────────────
    with tab4:
        st.subheader("Latest Raw Metrics")
        st.dataframe(df_metrics.tail(100).sort_values("timestamp", ascending=False), use_container_width=True)

else:
    st.warning("No metric data found yet. Make sure `metric_collector.py` is running.")
    st.info(f"Expected file: `{METRICS_CSV}`")

# ── Auto-refresh ───────────────────────────────────────────────────────────────
if auto_refresh:
    time.sleep(60)
    st.rerun()