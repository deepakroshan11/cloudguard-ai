# 🛡️ CloudGuard AI — Intelligent Cloud Monitoring & Self-Healing System

![Python](https://img.shields.io/badge/Python-3.12-blue?style=flat-square&logo=python)
![AWS](https://img.shields.io/badge/AWS-Free%20Tier-orange?style=flat-square&logo=amazonaws)
![ML](https://img.shields.io/badge/ML-Isolation%20Forest-purple?style=flat-square&logo=scikitlearn)
![Streamlit](https://img.shields.io/badge/Dashboard-Streamlit-red?style=flat-square&logo=streamlit)
![License](https://img.shields.io/badge/License-MIT-green?style=flat-square)
![Status](https://img.shields.io/badge/Status-Live-brightgreen?style=flat-square)

> A production-grade AWS cloud monitoring system that uses unsupervised machine learning (Isolation Forest) to detect anomalies in real-time EC2 metrics and automatically triggers self-healing actions — all within the AWS Free Tier.

## 🔴 Live Demo
- **Dashboard:** http://13.201.191.91:8501
- **GitHub:** https://github.com/deepakroshan11/cloudguard-ai

---

## 📸 Screenshots

### Real-Time Dashboard
![Dashboard](docs/screenshots/dashboard.png)

### Anomaly Detected — CPU Spike
![Anomaly](docs/screenshots/anomaly_detected.png)

### SNS Alert Email Received
![Email Alert](docs/screenshots/sns_alert_email.png)

### CloudWatch Metrics Graph
![CloudWatch](docs/screenshots/cloudwatch_metrics.png)

### Lambda Self-Healing Execution
![Lambda](docs/screenshots/lambda_execution.png)

---

## 🏗️ Architecture

```
Your EC2 Instance (t2.micro - Free Tier)
│
├── metric_collector.py   ──→  CloudWatch (real CPU, RAM, network, connections)
│                                    │
├── anomaly_detector.py   ←── pulls data every 5 min
│        │                    trains Isolation Forest on latest 200 points
│        │
│        ├── Anomaly found? ──→ SNS ──→ Email alert
│        │
│        └── Score < -0.15? ──→ Lambda (CloudGuardHealingFunction)
│                                    │
│                                    ├── CPU > 95%        → restart_ec2
│                                    ├── Connections >500 → block_ip
│                                    └── Mild anomaly     → scale_alert
│
└── dashboard/app.py  ──→ Streamlit UI at http://13.201.191.91:8501
```

---

## ✨ Features

- **Real-time metric collection** — CPU, memory, disk, network, connections, load average pushed to CloudWatch every 60s using `psutil`
- **Unsupervised ML anomaly detection** — Isolation Forest with 8 raw + 6 engineered features, retrained every 5 minutes
- **Intelligent self-healing** — restarts EC2 on CPU overload, blocks IPs on connection spikes
- **Email alerts** — instant SNS notifications on every anomaly
- **Live Streamlit dashboard** — real-time charts, anomaly timeline, healing history
- **100% Free Tier** — runs entirely within AWS Free Tier limits

---

## 🧠 How Isolation Forest Works

Isolation Forest detects anomalies by isolating data points using random splits. Normal points (surrounded by similar points) need many cuts to isolate. Anomalies (outliers) are isolated in very few cuts — **short path = anomaly**.

**Features used:**

| Raw Features | Engineered Features |
|---|---|
| CPU utilization | CPU delta (rate of change) |
| Memory utilization | Memory delta |
| Connection count | Connection delta |
| Process count | CPU rolling std dev |
| Network in/out MB | Connection rolling mean |
| Disk usage % | CPU / Load ratio |

The model retrains every 5 minutes on the latest 200 data points.

---

## 📁 Project Structure

```
cloudguard-ai/
├── config.py                    # All settings
├── requirements.txt
├── LICENSE
├── src/
│   ├── metric_collector.py      # Collects real EC2 metrics → CloudWatch
│   ├── anomaly_detector.py      # Isolation Forest + SNS + Lambda trigger
│   └── lambda_healing.py        # Self-healing Lambda (deploy to AWS)
├── dashboard/
│   └── app.py                   # Streamlit dashboard
├── docs/screenshots/            # Portfolio screenshots
├── models/                      # Saved model
└── logs/                        # CSV logs
```

---

## ⚙️ Quick Start

```bash
# SSH into EC2
ssh -i "cloudguard-key.pem" ubuntu@<ec2-ip>

# Install
pip3 install -r requirements.txt
mkdir -p logs models

# Run all three in background
nohup python3 src/metric_collector.py >> logs/collector.log 2>&1 &
nohup python3 src/anomaly_detector.py >> logs/detector.log 2>&1 &
nohup streamlit run dashboard/app.py --server.port 8501 >> logs/dashboard.log 2>&1 &

# Test — spike CPU to trigger anomaly
sudo apt install stress -y && stress --cpu 2 --timeout 300

# Watch it get caught
tail -f logs/detector.log
```

---

## 🧑‍💻 Author

**Deepak Roshan A** — AI & ML Engineering Student

[![LinkedIn](https://img.shields.io/badge/LinkedIn-deepakroshan--adr-blue?style=flat-square&logo=linkedin)](https://linkedin.com/in/deepakroshan-adr)
[![GitHub](https://img.shields.io/badge/GitHub-deepakroshan11-black?style=flat-square&logo=github)](https://github.com/deepakroshan11)

---

## 📄 License

MIT License — see [LICENSE](LICENSE) for details.
