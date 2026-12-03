"""Webhook / file payload → clustered incident → one Agent prompt input."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from aiops_agent.alerts.cluster import cluster_alerts, merge_to_primary
from aiops_agent.alerts.models import AgentIncidentInput, Incident, NormalizedAlert
from aiops_agent.alerts.normalize import normalize_payload


def build_prompt(incident: Incident) -> str:
    """Render a compact natural-language ops request for ``run_agent``."""
    labels = incident.labels
    where_parts = []
    for key in ("namespace", "service", "deployment", "job", "cluster", "region", "provider"):
        if labels.get(key):
            where_parts.append(f"{key}={labels[key]}")
    where = ", ".join(where_parts) if where_parts else "unspecified location"

    sample_lines: list[str] = []
    for alert in incident.sample_alerts:
        summary = (
            alert.annotations.get("summary")
            or alert.annotations.get("description")
            or alert.alertname
        )
        instance = alert.labels.get("instance") or alert.labels.get("pod") or ""
        suffix = f" instance={instance}" if instance else ""
        sample_lines.append(f"- [{alert.status}/{alert.severity}] {summary}{suffix}")

    samples = "\n".join(sample_lines) if sample_lines else "- (no sample alerts)"
    return (
        f"Investigate firing ops incident '{incident.title}' "
        f"(status={incident.status}, severity={incident.severity}) at {where}. "
        f"Noise reduction collapsed {incident.alert_count} raw alerts into "
        f"{incident.unique_fingerprints} unique fingerprint(s) "
        f"(suppressed_duplicates={incident.suppressed_count}). "
        f"incident_id={incident.incident_id}. "
        f"Sample evidence:\n{samples}\n"
        f"Produce one actionable fault conclusion with supporting evidence."
    )


def ingest_alerts(
    payload: dict[str, Any],
    *,
    source: str | None = None,
    sample_limit: int = 5,
) -> AgentIncidentInput:
    """Normalize → cluster/dedupe → single ``AgentIncidentInput``.

    If multiple clusters appear in one payload, the highest-severity / noisiest
    incident becomes the Agent prompt; others are counted in ``noise_reduction``.
    """
    alerts = normalize_payload(payload, source=source)
    incidents = cluster_alerts(alerts, sample_limit=sample_limit)
    primary = merge_to_primary(incidents)
    if primary is None:
        empty = Incident(
            incident_id="inc-empty",
            title="empty-alert-batch",
            summary="No alerts found in payload",
            status="unknown",
            severity="unknown",
            cluster_key="empty",
            alert_count=0,
            unique_fingerprints=0,
            sample_alerts=[],
            suppressed_count=0,
            source=source or "unknown",
        )
        return AgentIncidentInput(
            prompt=build_prompt(empty),
            incident=empty,
            noise_reduction={
                "raw_alerts": 0,
                "clusters": 0,
                "suppressed_duplicates": 0,
                "secondary_clusters": 0,
            },
        )

    secondary = [i for i in incidents if i.incident_id != primary.incident_id]
    suppressed = sum(i.suppressed_count for i in incidents)
    return AgentIncidentInput(
        prompt=build_prompt(primary),
        incident=primary,
        noise_reduction={
            "raw_alerts": len(alerts),
            "clusters": len(incidents),
            "suppressed_duplicates": suppressed,
            "secondary_clusters": len(secondary),
            "secondary_incident_ids": [i.incident_id for i in secondary],
        },
    )


def ingest_alert_file(
    path: str | Path,
    *,
    source: str | None = None,
    sample_limit: int = 5,
) -> AgentIncidentInput:
    """Load a JSON webhook fixture / dump and run the intake pipeline."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("alert payload must be a JSON object")
    return ingest_alerts(data, source=source, sample_limit=sample_limit)


def ingest_alert_batch(
    payloads: list[dict[str, Any]],
    *,
    source: str | None = None,
    sample_limit: int = 5,
) -> AgentIncidentInput:
    """Normalize many webhook bodies (e.g. buffered receives) as one batch."""
    alerts: list[NormalizedAlert] = []
    for payload in payloads:
        alerts.extend(normalize_payload(payload, source=source))
    # Reuse clustering via a synthetic wrapper by calling cluster directly.
    incidents = cluster_alerts(alerts, sample_limit=sample_limit)
    primary = merge_to_primary(incidents)
    if primary is None:
        return ingest_alerts({}, source=source, sample_limit=sample_limit)
    secondary = [i for i in incidents if i.incident_id != primary.incident_id]
    return AgentIncidentInput(
        prompt=build_prompt(primary),
        incident=primary,
        noise_reduction={
            "raw_alerts": len(alerts),
            "clusters": len(incidents),
            "suppressed_duplicates": sum(i.suppressed_count for i in incidents),
            "secondary_clusters": len(secondary),
            "secondary_incident_ids": [i.incident_id for i in secondary],
            "batch_payloads": len(payloads),
        },
    )
