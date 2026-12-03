"""Alert intake + denoise: webhook → normalize → cluster → Agent prompt."""

from aiops_agent.alerts.cluster import cluster_alerts, cluster_key_for, merge_to_primary
from aiops_agent.alerts.models import AgentIncidentInput, Incident, NormalizedAlert
from aiops_agent.alerts.normalize import detect_source, normalize_payload
from aiops_agent.alerts.pipeline import build_prompt, ingest_alert_file, ingest_alerts
from aiops_agent.alerts.server import serve_alert_webhook

__all__ = [
    "AgentIncidentInput",
    "Incident",
    "NormalizedAlert",
    "build_prompt",
    "cluster_alerts",
    "cluster_key_for",
    "detect_source",
    "ingest_alert_file",
    "ingest_alerts",
    "merge_to_primary",
    "normalize_payload",
    "serve_alert_webhook",
]
