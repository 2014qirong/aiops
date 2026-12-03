"""Cluster + de-dupe normalized alerts into incidents."""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from typing import Iterable

from aiops_agent.alerts.models import Incident, NormalizedAlert

# Labels that define "same failure surface" when AM group key is absent.
_CLUSTER_LABEL_KEYS = (
    "alertname",
    "namespace",
    "service",
    "job",
    "deployment",
    "workload",
    "cluster",
    "region",
    "provider",
)

_SEVERITY_RANK = {
    "critical": 4,
    "error": 3,
    "warning": 2,
    "info": 1,
    "unknown": 0,
}

_DEFAULT_SAMPLE_LIMIT = 5


def cluster_key_for(alert: NormalizedAlert) -> str:
    """Stable key: alertname + coarse location labels (not instance/pod)."""
    labels = alert.labels
    parts: list[str] = []
    for key in _CLUSTER_LABEL_KEYS:
        value = labels.get(key)
        if value:
            parts.append(f"{key}={value}")
    if not parts:
        parts.append(f"alertname={alert.alertname}")
    return "|".join(parts)


def _incident_id(cluster_key: str) -> str:
    return "inc-" + hashlib.sha1(cluster_key.encode("utf-8")).hexdigest()[:12]


def _pick_severity(alerts: Iterable[NormalizedAlert]) -> str:
    best = "unknown"
    best_rank = -1
    for alert in alerts:
        rank = _SEVERITY_RANK.get(alert.severity.lower(), 0)
        if rank > best_rank:
            best_rank = rank
            best = alert.severity.lower()
    return best


def _pick_status(alerts: list[NormalizedAlert]) -> str:
    if any(a.status == "firing" for a in alerts):
        return "firing"
    if alerts and all(a.status == "resolved" for a in alerts):
        return "resolved"
    return alerts[0].status if alerts else "unknown"


def _common_labels(alerts: list[NormalizedAlert]) -> dict[str, str]:
    if not alerts:
        return {}
    common = dict(alerts[0].labels)
    for alert in alerts[1:]:
        for key in list(common.keys()):
            if alert.labels.get(key) != common[key]:
                del common[key]
    # Always keep alertname when present on the first row.
    if alerts[0].alertname:
        common.setdefault("alertname", alerts[0].alertname)
    return common


def _summary_for(alerts: list[NormalizedAlert], *, unique: int, raw_count: int) -> str:
    head = alerts[0]
    ann = head.annotations.get("summary") or head.annotations.get("description") or head.alertname
    return (
        f"{ann} — {raw_count} raw alert(s), {unique} unique fingerprint(s), "
        f"status={_pick_status(alerts)}, severity={_pick_severity(alerts)}"
    )


def cluster_alerts(
    alerts: list[NormalizedAlert],
    *,
    sample_limit: int = _DEFAULT_SAMPLE_LIMIT,
) -> list[Incident]:
    """De-dupe by fingerprint, then group by cluster key → incidents.

    Within each cluster, duplicate fingerprints collapse (noise); sample
    alerts keep the first occurrence of each fingerprint up to ``sample_limit``.
    """
    if not alerts:
        return []

    buckets: OrderedDict[str, list[NormalizedAlert]] = OrderedDict()
    for alert in alerts:
        key = cluster_key_for(alert)
        buckets.setdefault(key, []).append(alert)

    incidents: list[Incident] = []
    for key, group in buckets.items():
        seen: OrderedDict[str, NormalizedAlert] = OrderedDict()
        for alert in group:
            if alert.fingerprint not in seen:
                seen[alert.fingerprint] = alert
        unique = list(seen.values())
        raw_count = len(group)
        suppressed = max(0, raw_count - len(unique))
        samples = unique[: max(1, sample_limit)]
        labels = _common_labels(unique)
        title = labels.get("alertname") or unique[0].alertname
        incidents.append(
            Incident(
                incident_id=_incident_id(key),
                title=title,
                summary=_summary_for(unique, unique=len(unique), raw_count=raw_count),
                status=_pick_status(unique),
                severity=_pick_severity(unique),
                cluster_key=key,
                labels=labels,
                alert_count=raw_count,
                unique_fingerprints=len(unique),
                sample_alerts=samples,
                suppressed_count=suppressed,
                source=unique[0].source,
            )
        )
    return incidents


def merge_to_primary(incidents: list[Incident]) -> Incident | None:
    """Pick one primary incident for a single Agent run (highest severity, then count)."""
    if not incidents:
        return None
    return sorted(
        incidents,
        key=lambda i: (_SEVERITY_RANK.get(i.severity, 0), i.alert_count, i.unique_fingerprints),
        reverse=True,
    )[0]
