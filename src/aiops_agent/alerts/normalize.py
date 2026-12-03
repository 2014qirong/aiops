"""Normalize vendor webhook payloads into ``NormalizedAlert`` rows.

Primary: Prometheus Alertmanager webhook JSON (v4).
Optional thin hooks: CloudWatch-shaped / Tencent Monitor-shaped batches.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from aiops_agent.alerts.models import NormalizedAlert

_SOURCE_ALERTMANAGER = "alertmanager"
_SOURCE_CLOUDWATCH = "cloudwatch"
_SOURCE_TENCENT = "tencent"
_SOURCE_GENERIC = "generic"


def detect_source(payload: dict[str, Any]) -> str:
    """Best-effort source detection for mixed webhook receivers."""
    if not isinstance(payload, dict):
        return _SOURCE_GENERIC
    if "alerts" in payload and (
        "groupLabels" in payload or "commonLabels" in payload or payload.get("version") in ("4", 4)
    ):
        return _SOURCE_ALERTMANAGER
    # Explicit / Tencent-shaped markers before CloudWatch AlarmName heuristic.
    if payload.get("source") in ("tencent", "qcloud", "tencent_monitor"):
        return _SOURCE_TENCENT
    if "AlarmId" in payload or "PolicyId" in payload or "alarmRecords" in payload:
        return _SOURCE_TENCENT
    # SNS → CloudWatch Alarm wrapper or direct AlarmName payload
    if "AlarmName" in payload or (
        isinstance(payload.get("Message"), str) and "AlarmName" in payload.get("Message", "")
    ):
        return _SOURCE_CLOUDWATCH
    if isinstance(payload.get("alerts"), list):
        return _SOURCE_ALERTMANAGER
    return _SOURCE_GENERIC


def _str_labels(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {str(k): "" if v is None else str(v) for k, v in raw.items()}


def _fingerprint_from_labels(labels: dict[str, str], *, prefix: str = "") -> str:
    keys = ("alertname", "namespace", "service", "job", "instance", "pod", "deployment")
    parts = [f"{k}={labels.get(k, '')}" for k in keys if labels.get(k)]
    if not parts:
        parts = [f"{k}={v}" for k, v in sorted(labels.items())]
    blob = "|".join(parts) or "empty"
    digest = hashlib.sha1(f"{prefix}:{blob}".encode("utf-8")).hexdigest()[:16]
    return digest


def _severity_from(labels: dict[str, str], annotations: dict[str, str]) -> str:
    for key in ("severity", "Severity", "priority", "Priority"):
        if labels.get(key):
            return labels[key].lower()
        if annotations.get(key):
            return annotations[key].lower()
    return "unknown"


def normalize_alertmanager(payload: dict[str, Any]) -> list[NormalizedAlert]:
    """Parse Alertmanager webhook body → normalized alerts."""
    alerts_raw = payload.get("alerts") or []
    if not isinstance(alerts_raw, list):
        return []
    out: list[NormalizedAlert] = []
    for item in alerts_raw:
        if not isinstance(item, dict):
            continue
        labels = _str_labels(item.get("labels"))
        annotations = _str_labels(item.get("annotations"))
        alertname = labels.get("alertname") or labels.get("alertName") or "unknown"
        status = str(item.get("status") or payload.get("status") or "unknown").lower()
        fp = str(item.get("fingerprint") or "").strip() or _fingerprint_from_labels(
            labels, prefix=_SOURCE_ALERTMANAGER
        )
        out.append(
            NormalizedAlert(
                fingerprint=fp,
                alertname=alertname,
                status=status,
                severity=_severity_from(labels, annotations),
                labels=labels,
                annotations=annotations,
                starts_at=_optional_str(item.get("startsAt")),
                ends_at=_optional_str(item.get("endsAt")),
                source=_SOURCE_ALERTMANAGER,
                raw_ref=_optional_str(item.get("generatorURL")),
            )
        )
    return out


def normalize_cloudwatch(payload: dict[str, Any]) -> list[NormalizedAlert]:
    """Thin CloudWatch / SNS-shaped adapter (optional).

    Accepts either the Alarm JSON itself or an SNS notification with a
    JSON ``Message`` string containing AlarmName / NewStateValue.
    """
    body = payload
    message = payload.get("Message")
    if isinstance(message, str) and message.strip().startswith("{"):
        try:
            body = json.loads(message)
        except json.JSONDecodeError:
            body = payload

    alarm_name = str(body.get("AlarmName") or body.get("alarm_name") or "").strip()
    if not alarm_name:
        return []
    state = str(body.get("NewStateValue") or body.get("StateValue") or "ALARM").lower()
    status = "firing" if state in {"alarm", "firing"} else ("resolved" if state in {"ok", "resolved"} else state)
    region = str(body.get("Region") or body.get("AWSRegion") or "")
    labels = {
        "alertname": alarm_name,
        "provider": "aws",
        "region": region,
    }
    dims = body.get("Trigger", {}).get("Dimensions") if isinstance(body.get("Trigger"), dict) else None
    if isinstance(dims, list):
        for dim in dims:
            if isinstance(dim, dict) and dim.get("name"):
                labels[str(dim["name"])] = str(dim.get("value") or "")
    annotations = {
        "summary": str(body.get("AlarmDescription") or alarm_name),
        "state_reason": str(body.get("NewStateReason") or body.get("StateReason") or ""),
    }
    fp = _fingerprint_from_labels(labels, prefix=_SOURCE_CLOUDWATCH)
    return [
        NormalizedAlert(
            fingerprint=fp,
            alertname=alarm_name,
            status=status,
            severity="critical" if status == "firing" else "info",
            labels=labels,
            annotations=annotations,
            starts_at=_optional_str(body.get("StateChangeTime")),
            source=_SOURCE_CLOUDWATCH,
            raw_ref=_optional_str(body.get("AlarmArn")),
        )
    ]


def normalize_tencent(payload: dict[str, Any]) -> list[NormalizedAlert]:
    """Thin Tencent Monitor / CLS-shaped adapter (optional).

    Supports a single alarm object or ``{"alarmRecords": [...]}``.
    """
    records = payload.get("alarmRecords")
    if isinstance(records, list):
        items = [r for r in records if isinstance(r, dict)]
    else:
        items = [payload]

    out: list[NormalizedAlert] = []
    for body in items:
        alarm_id = str(body.get("AlarmId") or body.get("alarm_id") or "").strip()
        policy = str(body.get("PolicyName") or body.get("policy_name") or body.get("PolicyId") or "tencent-alarm")
        alertname = str(body.get("AlarmName") or body.get("alarm_name") or policy).strip() or "tencent-alarm"
        status_raw = str(body.get("Status") or body.get("AlarmStatus") or body.get("status") or "firing")
        status = "firing" if status_raw.lower() in {"1", "firing", "alarm", "abnormal"} else status_raw.lower()
        labels = {
            "alertname": alertname,
            "provider": "tencent",
            "region": str(body.get("Region") or body.get("region") or ""),
            "namespace": str(body.get("Namespace") or body.get("namespace") or ""),
            "policy": policy,
        }
        if alarm_id:
            labels["alarm_id"] = alarm_id
        annotations = {
            "summary": str(body.get("Content") or body.get("content") or body.get("AlarmContent") or alertname),
        }
        fp = alarm_id or _fingerprint_from_labels(labels, prefix=_SOURCE_TENCENT)
        out.append(
            NormalizedAlert(
                fingerprint=fp,
                alertname=alertname,
                status=status,
                severity=str(body.get("Severity") or body.get("severity") or "warning").lower(),
                labels=labels,
                annotations=annotations,
                starts_at=_optional_str(body.get("FirstOccurTime") or body.get("OccurTime")),
                ends_at=_optional_str(body.get("RecoverTime")),
                source=_SOURCE_TENCENT,
                raw_ref=alarm_id or None,
            )
        )
    return out


def normalize_generic(payload: dict[str, Any]) -> list[NormalizedAlert]:
    """Last-resort: ``{"alerts": [...]}`` with label-like dicts."""
    alerts_raw = payload.get("alerts") or ([payload] if payload.get("alertname") else [])
    if not isinstance(alerts_raw, list):
        return []
    out: list[NormalizedAlert] = []
    for item in alerts_raw:
        if not isinstance(item, dict):
            continue
        labels = _str_labels(item.get("labels") or {k: v for k, v in item.items() if isinstance(v, (str, int, float))})
        annotations = _str_labels(item.get("annotations") or {})
        alertname = str(item.get("alertname") or labels.get("alertname") or "unknown")
        labels.setdefault("alertname", alertname)
        status = str(item.get("status") or "firing").lower()
        fp = str(item.get("fingerprint") or "").strip() or _fingerprint_from_labels(
            labels, prefix=_SOURCE_GENERIC
        )
        out.append(
            NormalizedAlert(
                fingerprint=fp,
                alertname=alertname,
                status=status,
                severity=_severity_from(labels, annotations),
                labels=labels,
                annotations=annotations,
                starts_at=_optional_str(item.get("starts_at") or item.get("startsAt")),
                ends_at=_optional_str(item.get("ends_at") or item.get("endsAt")),
                source=_SOURCE_GENERIC,
            )
        )
    return out


def normalize_payload(payload: dict[str, Any], *, source: str | None = None) -> list[NormalizedAlert]:
    """Dispatch to the right adapter; ``source`` overrides autodetection."""
    kind = (source or detect_source(payload) or _SOURCE_GENERIC).lower()
    if kind in {_SOURCE_ALERTMANAGER, "prometheus", "am"}:
        return normalize_alertmanager(payload)
    if kind in {_SOURCE_CLOUDWATCH, "aws", "sns"}:
        return normalize_cloudwatch(payload)
    if kind in {_SOURCE_TENCENT, "qcloud", "tencent_monitor"}:
        return normalize_tencent(payload)
    return normalize_generic(payload)


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.startswith("0001-01-01"):
        return None
    return text
