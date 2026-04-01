import os
import sys
import time
import pickle
import logging
import signal
import csv
from datetime import datetime, timedelta, timezone

import boto3
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler
from botocore.exceptions import ClientError

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import (
    AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_REGION,
    EC2_INSTANCE_ID, CW_NAMESPACE, SNS_TOPIC_ARN,
    TRAINING_WINDOW_POINTS, CONTAMINATION_RATE,
    MIN_POINTS_FOR_DETECTION, DETECTION_INTERVAL_SEC,
    HEALING_SCORE_THRESHOLD, HEALING_COOLDOWN_SEC,
    MODEL_PATH, METRICS_CSV, ANOMALY_LOG, HEALING_LOG,
    LOG_DIR, MODEL_DIR
)

# ── Logging setup ────────────────────────────────────────────────────────────
os.makedirs(LOG_DIR,   exist_ok=True)
os.makedirs(MODEL_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  [DETECTOR]   %(levelname)s  %(message)s",
    handlers=[
        logging.FileHandler(f"{LOG_DIR}/detector.log"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

# ── Graceful shutdown ─────────────────────────────────────────────────────────
_running = True
def _shutdown(sig, frame):
    global _running
    log.info("Shutdown signal — stopping detector.")
    _running = False

signal.signal(signal.SIGTERM, _shutdown)
signal.signal(signal.SIGINT, _shutdown)

# ── Metric names to use as features ─────────────────────────────────────────
FEATURE_COLUMNS = [
    "CPUUtilization",
    "MemoryUtilization",
    "ConnectionCount",
    "ProcessCount",
    "NetworkInMB",
    "NetworkOutMB",
    "DiskUsagePercent",
    "LoadAverage1m",
]


# ── AWS clients ──────────────────────────────────────────────────────────────
def make_cw_client():
    return boto3.client(
        "cloudwatch",
        region_name=AWS_REGION,
        aws_access_key_id=AWS_ACCESS_KEY_ID,
        aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
    )

def make_lambda_client():
    return boto3.client(
        "lambda",
        region_name=AWS_REGION,
        aws_access_key_id=AWS_ACCESS_KEY_ID,
        aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
    )

def make_sns_client():
    return boto3.client(
        "sns",
        region_name=AWS_REGION,
        aws_access_key_id=AWS_ACCESS_KEY_ID,
        aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
    )


# ── Data loading ─────────────────────────────────────────────────────────────
def load_metrics_from_csv(n_rows: int = TRAINING_WINDOW_POINTS) -> pd.DataFrame:
    """
    Load the last n_rows from the local metrics CSV written by metric_collector.
    Falls back to CloudWatch API if the CSV doesn't exist yet.
    """
    if os.path.isfile(METRICS_CSV):
        try:
            df = pd.read_csv(METRICS_CSV, parse_dates=["timestamp"])
            df = df.sort_values("timestamp").tail(n_rows).reset_index(drop=True)
            log.info("Loaded %d rows from local CSV.", len(df))
            return df
        except Exception as exc:
            log.warning("CSV read failed (%s) — falling back to CloudWatch API.", exc)

    return load_metrics_from_cloudwatch(n_points=n_rows)


def load_metrics_from_cloudwatch(n_points: int = 200) -> pd.DataFrame:
    """
    Pull the last n_points * 1-minute data points from CloudWatch.
    Merges all metrics into a single DataFrame on timestamp.
    """
    cw_client  = make_cw_client()
    end_time   = datetime.now(timezone.utc)
    start_time = end_time - timedelta(minutes=n_points + 10)
    all_series = {}

    for metric_name in FEATURE_COLUMNS:
        try:
            response = cw_client.get_metric_statistics(
                Namespace=CW_NAMESPACE,
                MetricName=metric_name,
                Dimensions=[{"Name": "InstanceId", "Value": EC2_INSTANCE_ID}],
                StartTime=start_time,
                EndTime=end_time,
                Period=60,
                Statistics=["Average"],
            )
            points = {
                p["Timestamp"]: p["Average"]
                for p in response.get("Datapoints", [])
            }
            all_series[metric_name] = points
        except ClientError as exc:
            log.error("CloudWatch fetch failed for %s: %s", metric_name, exc)

    if not all_series:
        return pd.DataFrame()

    df = pd.DataFrame(all_series)
    df.index.name = "timestamp"
    df = df.sort_index().dropna().reset_index()
    log.info("Loaded %d rows from CloudWatch API.", len(df))
    return df


# ── Model save / load ─────────────────────────────────────────────────────────
class ModelBundle:
    """Wraps the IsolationForest model + the scaler together."""
    def __init__(self, model: IsolationForest, scaler: StandardScaler):
        self.model  = model
        self.scaler = scaler

def save_model(bundle: ModelBundle):
    with open(MODEL_PATH, "wb") as f:
        pickle.dump(bundle, f)
    log.info("Model saved to %s", MODEL_PATH)

def load_model() -> ModelBundle | None:
    if os.path.isfile(MODEL_PATH):
        with open(MODEL_PATH, "rb") as f:
            bundle = pickle.load(f)
        log.info("Loaded existing model from %s", MODEL_PATH)
        return bundle
    return None


# ── Feature engineering ──────────────────────────────────────────────────────
def build_features(df: pd.DataFrame) -> pd.DataFrame:
    """
    Adds derived features on top of the raw metrics.
    These help Isolation Forest catch subtle patterns.
    """
    df = df.copy()

    # Rate of change features (delta between consecutive rows)
    df["CPU_delta"]     = df["CPUUtilization"].diff().fillna(0)
    df["Mem_delta"]     = df["MemoryUtilization"].diff().fillna(0)
    df["Conn_delta"]    = df["ConnectionCount"].diff().fillna(0)

    # Rolling statistics (3-point rolling window)
    df["CPU_rolling_std"]  = df["CPUUtilization"].rolling(3, min_periods=1).std().fillna(0)
    df["Conn_rolling_mean"] = df["ConnectionCount"].rolling(3, min_periods=1).mean().fillna(0)

    # CPU / Load ratio — spikes here mean overloaded process density
    df["CPU_Load_ratio"] = df["CPUUtilization"] / (df["LoadAverage1m"].replace(0, 0.01))

    return df

ENGINEERED_COLUMNS = FEATURE_COLUMNS + [
    "CPU_delta", "Mem_delta", "Conn_delta",
    "CPU_rolling_std", "Conn_rolling_mean", "CPU_Load_ratio",
]


# ── Train / retrain model ────────────────────────────────────────────────────
def train_model(df: pd.DataFrame) -> ModelBundle:
    """
    Trains a fresh Isolation Forest on the provided DataFrame.
    Scales features first for better anomaly separation.
    """
    df_feat = build_features(df)

    # Keep only columns that exist in the DataFrame
    cols = [c for c in ENGINEERED_COLUMNS if c in df_feat.columns]
    X    = df_feat[cols].values

    scaler  = StandardScaler()
    X_scaled = scaler.fit_transform(X)

    model = IsolationForest(
        n_estimators=150,       # 150 trees — good balance of accuracy vs speed
        contamination=CONTAMINATION_RATE,
        max_samples="auto",
        random_state=42,
        n_jobs=-1,              # use all CPU cores
        bootstrap=False,
    )
    model.fit(X_scaled)

    log.info(
        "Model trained on %d samples, %d features, contamination=%.2f",
        len(X), len(cols), CONTAMINATION_RATE,
    )
    return ModelBundle(model=model, scaler=scaler)


# ── Detect anomalies on latest data ─────────────────────────────────────────
def detect_anomalies(df: pd.DataFrame, bundle: ModelBundle) -> pd.DataFrame:
    """
    Runs the trained model on every row of df.
    Adds columns:
      - anomaly_label:  1 = normal, -1 = anomaly
      - anomaly_score:  raw decision function (more negative = more anomalous)
      - is_anomaly:     bool convenience column
    """
    df_feat = build_features(df)
    cols    = [c for c in ENGINEERED_COLUMNS if c in df_feat.columns]
    X       = df_feat[cols].values
    X_scaled = bundle.scaler.transform(X)

    df = df.copy()
    df["anomaly_label"] = bundle.model.predict(X_scaled)        # 1 or -1
    df["anomaly_score"] = bundle.model.decision_function(X_scaled)  # float
    df["is_anomaly"]    = df["anomaly_label"] == -1

    n_anomalies = df["is_anomaly"].sum()
    log.info(
        "Detection run on %d rows → %d anomalies found (%.1f%%)",
        len(df), n_anomalies, 100 * n_anomalies / max(len(df), 1),
    )
    return df


# ── Log anomalies ─────────────────────────────────────────────────────────────
def log_anomalies(df: pd.DataFrame):
    """Append anomalous rows to the anomaly log CSV."""
    anomalies = df[df["is_anomaly"]].copy()
    if anomalies.empty:
        return

    file_exists = os.path.isfile(ANOMALY_LOG)
    anomalies["logged_at"] = datetime.now(timezone.utc).isoformat()

    anomalies.to_csv(ANOMALY_LOG, mode="a", header=not file_exists, index=False)
    log.warning("Logged %d anomaly rows to %s", len(anomalies), ANOMALY_LOG)


# ── SNS alert ─────────────────────────────────────────────────────────────────
def send_sns_alert(anomaly_row: pd.Series, sns_client):
    """Send an SNS email alert for a detected anomaly."""
    ts  = anomaly_row.get("timestamp", "N/A")
    msg = (
        f"⚠️  CloudGuard AI — Anomaly Detected\n\n"
        f"Instance  : {EC2_INSTANCE_ID}\n"
        f"Timestamp : {ts}\n\n"
        f"  CPU Utilization  : {anomaly_row.get('CPUUtilization', 'N/A'):.1f}%\n"
        f"  Memory           : {anomaly_row.get('MemoryUtilization', 'N/A'):.1f}%\n"
        f"  Connections      : {anomaly_row.get('ConnectionCount', 'N/A'):.0f}\n"
        f"  Load Average     : {anomaly_row.get('LoadAverage1m', 'N/A'):.2f}\n"
        f"  Anomaly Score    : {anomaly_row.get('anomaly_score', 'N/A'):.4f}\n\n"
        f"Self-healing action may be triggered if score < {HEALING_SCORE_THRESHOLD}.\n"
        f"Check dashboard for details."
    )
    try:
        sns_client.publish(
            TopicArn=SNS_TOPIC_ARN,
            Subject=f"[CloudGuard AI] Anomaly on {EC2_INSTANCE_ID}",
            Message=msg,
        )
        log.info("SNS alert sent.")
    except ClientError as exc:
        log.error("SNS publish failed: %s", exc)


# ── Trigger Lambda for self-healing ──────────────────────────────────────────
_last_healing_time: datetime | None = None

def maybe_trigger_healing(anomaly_row: pd.Series, lambda_client):
    """
    Calls the self-healing Lambda only if:
    1. Anomaly score is below the threshold (severe anomaly)
    2. Cooldown period has passed since last healing
    """
    global _last_healing_time
    score = anomaly_row.get("anomaly_score", 0)

    if score >= HEALING_SCORE_THRESHOLD:
        log.info("Score %.4f above threshold — no healing needed.", score)
        return

    now = datetime.now(timezone.utc)
    if _last_healing_time:
        elapsed = (now - _last_healing_time).total_seconds()
        if elapsed < HEALING_COOLDOWN_SEC:
            log.info("Healing cooldown active — %.0f seconds remaining.", HEALING_COOLDOWN_SEC - elapsed)
            return

    import json
    payload = {
        "instance_id":    EC2_INSTANCE_ID,
        "anomaly_score":  float(score),
        "cpu":            float(anomaly_row.get("CPUUtilization", 0)),
        "memory":         float(anomaly_row.get("MemoryUtilization", 0)),
        "connections":    float(anomaly_row.get("ConnectionCount", 0)),
        "triggered_at":   now.isoformat(),
        "action":         "auto_heal",
    }

    try:
        lambda_client.invoke(
            FunctionName="CloudGuardHealingFunction",
            InvocationType="Event",      # async — fire and forget
            Payload=json.dumps(payload).encode(),
        )
        _last_healing_time = now
        log.warning(
            "Self-healing Lambda triggered! Score=%.4f, Payload=%s",
            score, payload,
        )
        # Write to healing log
        _write_healing_log(payload)
    except ClientError as exc:
        log.error("Lambda invocation failed: %s", exc)


def _write_healing_log(payload: dict):
    file_exists = os.path.isfile(HEALING_LOG)
    with open(HEALING_LOG, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=payload.keys())
        if not file_exists:
            writer.writeheader()
        writer.writerow(payload)


# ── Main loop ────────────────────────────────────────────────────────────────
def main():
    log.info("=" * 60)
    log.info("CloudGuard AI — Anomaly Detector starting")
    log.info("Interval: %d sec | Contamination: %.2f | Threshold: %.2f",
             DETECTION_INTERVAL_SEC, CONTAMINATION_RATE, HEALING_SCORE_THRESHOLD)
    log.info("=" * 60)

    sns_client    = make_sns_client()
    lambda_client = make_lambda_client()
    model_bundle  = load_model()   # try to load a previously trained model
    run_count     = 0

    while _running:
        run_count += 1
        log.info("─── Detection run #%d ───", run_count)

        # 1. Load latest metrics
        df = load_metrics_from_csv(n_rows=TRAINING_WINDOW_POINTS)

        if len(df) < MIN_POINTS_FOR_DETECTION:
            log.info(
                "Only %d data points so far (need %d). Waiting for more data...",
                len(df), MIN_POINTS_FOR_DETECTION,
            )
        else:
            # 2. Retrain model every run (online retraining — always latest data)
            model_bundle = train_model(df)
            save_model(model_bundle)

            # 3. Detect anomalies on the full dataset
            results = detect_anomalies(df, model_bundle)

            # 4. Log all anomalies
            log_anomalies(results)

            # 5. Act on the most recent row only
            latest = results.iloc[-1]
            if latest["is_anomaly"]:
                log.warning(
                    "ANOMALY in latest reading — Score: %.4f | "
                    "CPU: %.1f%% | MEM: %.1f%% | CONN: %.0f",
                    latest["anomaly_score"],
                    latest.get("CPUUtilization", 0),
                    latest.get("MemoryUtilization", 0),
                    latest.get("ConnectionCount", 0),
                )
                send_sns_alert(latest, sns_client)
                maybe_trigger_healing(latest, lambda_client)
            else:
                log.info(
                    "Latest reading normal — Score: %.4f | "
                    "CPU: %.1f%% | MEM: %.1f%%",
                    latest["anomaly_score"],
                    latest.get("CPUUtilization", 0),
                    latest.get("MemoryUtilization", 0),
                )

        # Sleep until next detection cycle
        for _ in range(DETECTION_INTERVAL_SEC):
            if not _running:
                break
            time.sleep(1)

    log.info("Detector stopped after %d runs.", run_count)


if __name__ == "__main__":
    main()