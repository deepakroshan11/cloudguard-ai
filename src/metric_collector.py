import time
import json
import logging
import os
import sys
import signal
from datetime import datetime, timezone

import boto3
import psutil
from botocore.exceptions import ClientError, NoCredentialsError

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import (
    AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_REGION,
    EC2_INSTANCE_ID, CW_NAMESPACE, CW_COLLECTION_INTERVAL_SEC,
    S3_BUCKET_NAME, METRICS_CSV, LOG_DIR
)

# ── Logging setup ────────────────────────────────────────────────────────────
os.makedirs(LOG_DIR, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  [COLLECTOR]  %(levelname)s  %(message)s",
    handlers=[
        logging.FileHandler(f"{LOG_DIR}/collector.log"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

# ── Graceful shutdown on SIGTERM/SIGINT ─────────────────────────────────────
_running = True
def _shutdown(sig, frame):
    global _running
    log.info("Shutdown signal received — stopping collector.")
    _running = False

signal.signal(signal.SIGTERM, _shutdown)
signal.signal(signal.SIGINT, _shutdown)


# ── AWS clients ──────────────────────────────────────────────────────────────
def get_cloudwatch_client():
    return boto3.client(
        "cloudwatch",
        region_name=AWS_REGION,
        aws_access_key_id=AWS_ACCESS_KEY_ID,
        aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
    )

def get_s3_client():
    return boto3.client(
        "s3",
        region_name=AWS_REGION,
        aws_access_key_id=AWS_ACCESS_KEY_ID,
        aws_secret_access_key=AWS_SECRET_ACCESS_KEY,
    )


# ── Metric collection ────────────────────────────────────────────────────────
def collect_metrics() -> dict:
    """
    Read real system metrics from the OS using psutil.
    Returns a flat dict of metric_name -> float value.
    """
    # CPU — 1-second sample for accuracy
    cpu_percent      = psutil.cpu_percent(interval=1)
    cpu_freq         = psutil.cpu_freq()
    cpu_freq_mhz     = cpu_freq.current if cpu_freq else 0.0

    # Memory
    mem              = psutil.virtual_memory()
    mem_percent      = mem.percent
    mem_available_mb = mem.available / (1024 ** 2)

    # Disk I/O — delta since last call
    disk_io          = psutil.disk_io_counters()
    disk_read_mb     = disk_io.read_bytes  / (1024 ** 2) if disk_io else 0.0
    disk_write_mb    = disk_io.write_bytes / (1024 ** 2) if disk_io else 0.0

    # Network I/O
    net_io           = psutil.net_io_counters()
    net_in_mb        = net_io.bytes_recv / (1024 ** 2) if net_io else 0.0
    net_out_mb       = net_io.bytes_sent / (1024 ** 2) if net_io else 0.0

    # Processes & connections
    process_count    = len(psutil.pids())
    try:
        connection_count = len(psutil.net_connections(kind="inet"))
    except (psutil.AccessDenied, PermissionError):
        connection_count = 0

    # Disk usage percentage on root
    disk_usage       = psutil.disk_usage("/").percent

    # System load average (1-minute) — only on Linux
    try:
        load_avg_1m  = psutil.getloadavg()[0]
    except AttributeError:
        load_avg_1m  = 0.0

    return {
        "CPUUtilization":      round(cpu_percent,      2),
        "CPUFrequencyMHz":     round(cpu_freq_mhz,     2),
        "MemoryUtilization":   round(mem_percent,       2),
        "MemoryAvailableMB":   round(mem_available_mb,  2),
        "DiskReadMB":          round(disk_read_mb,      4),
        "DiskWriteMB":         round(disk_write_mb,     4),
        "NetworkInMB":         round(net_in_mb,         4),
        "NetworkOutMB":        round(net_out_mb,        4),
        "ProcessCount":        float(process_count),
        "ConnectionCount":     float(connection_count),
        "DiskUsagePercent":    round(disk_usage,        2),
        "LoadAverage1m":       round(load_avg_1m,       4),
    }


# ── Push to CloudWatch ───────────────────────────────────────────────────────
def push_to_cloudwatch(cw_client, metrics: dict, timestamp: datetime) -> bool:
    """
    Sends all metrics as a single batch to CloudWatch.
    Returns True on success, False on failure.
    """
    metric_data = []
    for metric_name, value in metrics.items():
        metric_data.append({
            "MetricName": metric_name,
            "Dimensions": [
                {"Name": "InstanceId", "Value": EC2_INSTANCE_ID},
                {"Name": "Environment", "Value": "production"},
            ],
            "Timestamp": timestamp,
            "Value":     value,
            "Unit":      _get_unit(metric_name),
        })

    # CloudWatch accepts max 20 metrics per put_metric_data call
    for i in range(0, len(metric_data), 20):
        chunk = metric_data[i:i + 20]
        try:
            cw_client.put_metric_data(
                Namespace=CW_NAMESPACE,
                MetricData=chunk,
            )
        except (ClientError, NoCredentialsError) as exc:
            log.error("CloudWatch push failed: %s", exc)
            return False

    return True


def _get_unit(metric_name: str) -> str:
    """Map metric names to CloudWatch unit strings."""
    unit_map = {
        "CPUUtilization":    "Percent",
        "MemoryUtilization": "Percent",
        "DiskUsagePercent":  "Percent",
        "MemoryAvailableMB": "Megabytes",
        "DiskReadMB":        "Megabytes",
        "DiskWriteMB":       "Megabytes",
        "NetworkInMB":       "Megabytes",
        "NetworkOutMB":      "Megabytes",
        "CPUFrequencyMHz":   "None",
        "ProcessCount":      "Count",
        "ConnectionCount":   "Count",
        "LoadAverage1m":     "None",
    }
    return unit_map.get(metric_name, "None")


# ── Append to local CSV ──────────────────────────────────────────────────────
def append_to_csv(metrics: dict, timestamp: datetime):
    """
    Keeps a rolling local CSV for the Isolation Forest to read.
    Creates the file with headers on first run.
    """
    import csv
    file_exists = os.path.isfile(METRICS_CSV)
    fieldnames  = ["timestamp"] + list(metrics.keys())

    with open(METRICS_CSV, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        row = {"timestamp": timestamp.isoformat(), **metrics}
        writer.writerow(row)


# ── Upload CSV to S3 (every 10 cycles) ──────────────────────────────────────
def upload_csv_to_s3(s3_client, cycle: int):
    """Upload the metrics CSV to S3 every 10 collection cycles."""
    if cycle % 10 != 0:
        return
    try:
        s3_key = f"metrics/metrics_history_{datetime.now().strftime('%Y%m%d')}.csv"
        s3_client.upload_file(METRICS_CSV, S3_BUCKET_NAME, s3_key)
        log.info("Uploaded metrics CSV to s3://%s/%s", S3_BUCKET_NAME, s3_key)
    except (ClientError, FileNotFoundError) as exc:
        log.warning("S3 upload skipped: %s", exc)


# ── Main loop ────────────────────────────────────────────────────────────────
def main():
    log.info("=" * 60)
    log.info("CloudGuard AI — Metric Collector starting")
    log.info("Instance: %s | Namespace: %s", EC2_INSTANCE_ID, CW_NAMESPACE)
    log.info("Interval: %d seconds", CW_COLLECTION_INTERVAL_SEC)
    log.info("=" * 60)

    cw_client = get_cloudwatch_client()
    s3_client = get_s3_client()
    cycle     = 0

    while _running:
        cycle    += 1
        timestamp = datetime.now(timezone.utc)

        try:
            # 1. Collect real metrics
            metrics = collect_metrics()

            # 2. Push to CloudWatch
            success = push_to_cloudwatch(cw_client, metrics, timestamp)
            if success:
                log.info(
                    "Cycle %4d | CPU: %5.1f%%  MEM: %5.1f%%  CONN: %4.0f  PROC: %4.0f",
                    cycle,
                    metrics["CPUUtilization"],
                    metrics["MemoryUtilization"],
                    metrics["ConnectionCount"],
                    metrics["ProcessCount"],
                )
            else:
                log.warning("Cycle %d — CloudWatch push failed, metrics saved locally only.", cycle)

            # 3. Append to local CSV
            append_to_csv(metrics, timestamp)

            # 4. Periodically upload to S3
            upload_csv_to_s3(s3_client, cycle)

        except Exception as exc:
            log.exception("Unexpected error in cycle %d: %s", cycle, exc)

        # Sleep until next collection, but check _running every second
        for _ in range(CW_COLLECTION_INTERVAL_SEC):
            if not _running:
                break
            time.sleep(1)

    log.info("Collector stopped cleanly after %d cycles.", cycle)


if __name__ == "__main__":
    main()