import os
 
# ─────────────────────────────────────────────
# AWS CREDENTIALS (paste your IAM keys here)
# ─────────────────────────────────────────────
AWS_ACCESS_KEY_ID     = os.getenv("AWS_ACCESS_KEY_ID", "YOUR_ACCESS_KEY")
AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY", "YOUR_SECRET_KEY") 
# ─────────────────────────────────────────────
# YOUR INFRASTRUCTURE
# ─────────────────────────────────────────────
EC2_INSTANCE_ID = "i-0be53111412d409b2"
S3_BUCKET_NAME = "cloudguard-logs-deepak"
SNS_TOPIC_ARN = "arn:aws:sns:ap-south-1:871159689074:CloudGuardAlerts"
AWS_REGION = "ap-south-1"
 
# ─────────────────────────────────────────────
# CLOUDWATCH SETTINGS
# ─────────────────────────────────────────────
CW_NAMESPACE         = "CloudGuardAI"         # Custom namespace in CloudWatch
CW_COLLECTION_INTERVAL_SEC = 60              # Push metrics every 60 seconds
 
# ─────────────────────────────────────────────
# ANOMALY DETECTION SETTINGS
# ─────────────────────────────────────────────
# How many past data points to use for training the model
TRAINING_WINDOW_POINTS  = 200
 
# Isolation Forest contamination: expected fraction of anomalies (1% = 0.01)
CONTAMINATION_RATE      = 0.05   # 5% — tune this if too many false alerts
 
# Minimum data points needed before model starts detecting
MIN_POINTS_FOR_DETECTION = 50
 
# How often to run anomaly detection (seconds)
DETECTION_INTERVAL_SEC  = 300    # every 5 minutes
 
# ─────────────────────────────────────────────
# SELF-HEALING THRESHOLDS
# ─────────────────────────────────────────────
# If anomaly score is below this, trigger self-healing (more negative = worse)
HEALING_SCORE_THRESHOLD = -0.15
 
# How long to wait before healing the same instance again (seconds)
HEALING_COOLDOWN_SEC    = 600    # 10 minutes
 
# ─────────────────────────────────────────────
# LOCAL PATHS
# ─────────────────────────────────────────────
LOG_DIR        = "logs"
MODEL_DIR      = "models"
MODEL_PATH     = f"{MODEL_DIR}/isolation_forest.pkl"
METRICS_CSV    = f"{LOG_DIR}/metrics_history.csv"
ANOMALY_LOG    = f"{LOG_DIR}/anomaly_log.csv"
HEALING_LOG    = f"{LOG_DIR}/healing_log.csv"