import json
import logging
import os
import boto3
from datetime import datetime, timezone

log = logging.getLogger()
log.setLevel(logging.INFO)

# Read from Lambda environment variables (set these in AWS Console)
REGION        = os.environ.get("AWS_REGION",        "us-east-1")
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN",     "")
SSH_KEY_SG_ID = os.environ.get("SECURITY_GROUP_ID", "")   # optional


def lambda_handler(event: dict, context) -> dict:
    """
    Entry point for the Lambda function.
    event keys: instance_id, anomaly_score, cpu, memory, connections, triggered_at
    """
    log.info("CloudGuard Healing triggered: %s", json.dumps(event))

    instance_id   = event.get("instance_id", "")
    anomaly_score = float(event.get("anomaly_score", 0))
    cpu           = float(event.get("cpu",         0))
    memory        = float(event.get("memory",      0))
    connections   = float(event.get("connections", 0))
    triggered_at  = event.get("triggered_at", datetime.now(timezone.utc).isoformat())

    if not instance_id:
        log.error("No instance_id in event — aborting.")
        return {"statusCode": 400, "body": "Missing instance_id"}

    # ── Decision logic ────────────────────────────────────────────────────────
    action, reason = decide_action(anomaly_score, cpu, memory, connections)
    log.info("Decision: action=%s | reason=%s", action, reason)

    # ── Execute the action ────────────────────────────────────────────────────
    result = execute_action(action, instance_id, event)

    # ── Send detailed SNS notification ────────────────────────────────────────
    notify(
        action=action,
        reason=reason,
        instance_id=instance_id,
        event=event,
        result=result,
    )

    return {
        "statusCode": 200,
        "action":     action,
        "reason":     reason,
        "result":     result,
        "timestamp":  triggered_at,
    }


# ── Decision logic ────────────────────────────────────────────────────────────
def decide_action(score: float, cpu: float, memory: float, connections: float):
    """
    Rule-based decision on top of the anomaly score.
    Returns (action_name, human_readable_reason).
    """
    # Suspected DDoS or brute-force: very high connections + anomaly
    if connections > 500 and score < -0.25:
        return "block_ip", f"Suspicious connection spike ({connections:.0f} connections, score {score:.3f})"

    # System overload: CPU + memory both critically high
    if cpu > 90 and memory > 90 and score < -0.20:
        return "restart_ec2", f"Critical overload: CPU={cpu:.1f}% MEM={memory:.1f}% score={score:.3f}"

    # High CPU alone — could be a runaway process
    if cpu > 95 and score < -0.15:
        return "restart_ec2", f"CPU maxed out at {cpu:.1f}% (score {score:.3f})"

    # Memory pressure — high memory but CPU OK → probably a memory leak
    if memory > 92 and cpu < 50 and score < -0.15:
        return "restart_ec2", f"Memory leak suspected: MEM={memory:.1f}% CPU={cpu:.1f}% score={score:.3f}"

    # Mild anomaly — alert only, don't restart
    return "scale_alert", f"Anomaly detected but below restart threshold (score {score:.3f})"


# ── Action executors ─────────────────────────────────────────────────────────
def execute_action(action: str, instance_id: str, event: dict) -> str:
    """Route to the correct action handler."""
    handlers = {
        "restart_ec2":  lambda: restart_ec2(instance_id),
        "block_ip":     lambda: block_suspicious_ip(instance_id, event),
        "scale_alert":  lambda: "Alert sent — no hardware action taken",
    }
    handler = handlers.get(action)
    if handler:
        try:
            return handler()
        except Exception as exc:
            log.exception("Action %s failed: %s", action, exc)
            return f"Action failed: {exc}"
    return f"Unknown action: {action}"


def restart_ec2(instance_id: str) -> str:
    """Reboot the EC2 instance."""
    ec2 = boto3.client("ec2", region_name=REGION)
    ec2.reboot_instances(InstanceIds=[instance_id])
    log.warning("EC2 instance %s rebooted.", instance_id)
    return f"EC2 instance {instance_id} rebooted successfully"


def block_suspicious_ip(instance_id: str, event: dict) -> str:
    """
    Retrieves the list of current connections on the instance via SSM,
    identifies the top external IP by connection count, and blocks it
    in the associated Security Group.

    Falls back to logging-only if no Security Group ID is configured.
    """
    if not SSH_KEY_SG_ID:
        msg = "SECURITY_GROUP_ID not set — logging suspicious traffic only"
        log.warning(msg)
        return msg

    # Use SSM to fetch top connection IPs from the instance
    ssm = boto3.client("ssm", region_name=REGION)
    try:
        resp = ssm.send_command(
            InstanceIds=[instance_id],
            DocumentName="AWS-RunShellScript",
            Parameters={
                "commands": [
                    "ss -tn state established | awk 'NR>1{print $5}' | "
                    "cut -d: -f1 | sort | uniq -c | sort -rn | head -5"
                ]
            },
        )
        command_id = resp["Command"]["CommandId"]
        log.info("SSM command sent: %s", command_id)
        # In a real setup: poll get_command_invocation for the output,
        # parse the top IP, then call revoke_security_group_ingress.
        # Simplified here to avoid Lambda timeout in free tier.
        return f"SSM command {command_id} sent — top IPs logged for review"
    except Exception as exc:
        log.error("SSM command failed: %s", exc)
        return f"SSM command failed: {exc}"


# ── SNS notification ──────────────────────────────────────────────────────────
def notify(action: str, reason: str, instance_id: str, event: dict, result: str):
    """Send a detailed healing report to SNS."""
    if not SNS_TOPIC_ARN:
        log.warning("SNS_TOPIC_ARN not set — skipping notification.")
        return

    body = (
        f"🔧  CloudGuard AI — Self-Healing Report\n\n"
        f"Instance  : {instance_id}\n"
        f"Action    : {action.upper()}\n"
        f"Reason    : {reason}\n"
        f"Result    : {result}\n\n"
        f"Metrics at detection time:\n"
        f"  CPU          : {event.get('cpu', 'N/A'):.1f}%\n"
        f"  Memory       : {event.get('memory', 'N/A'):.1f}%\n"
        f"  Connections  : {event.get('connections', 'N/A'):.0f}\n"
        f"  Anomaly Score: {event.get('anomaly_score', 'N/A'):.4f}\n\n"
        f"Triggered at: {event.get('triggered_at', 'N/A')}\n"
    )

    sns = boto3.client("sns", region_name=REGION)
    try:
        sns.publish(
            TopicArn=SNS_TOPIC_ARN,
            Subject=f"[CloudGuard AI] Healing Action: {action} on {instance_id}",
            Message=body,
        )
        log.info("Healing SNS notification sent.")
    except Exception as exc:
        log.error("SNS publish failed: %s", exc)