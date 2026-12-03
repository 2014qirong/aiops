"""Contract tests for alert intake + denoise MVP."""

from __future__ import annotations

import json
import threading
from http.client import HTTPConnection
from pathlib import Path

import pytest

from aiops_agent.alerts.cluster import cluster_alerts, cluster_key_for
from aiops_agent.alerts.normalize import detect_source, normalize_payload
from aiops_agent.alerts.pipeline import ingest_alert_file, ingest_alerts
from aiops_agent.alerts.server import AlertWebhookServer
from aiops_agent.cli import main

FIXTURES = Path(__file__).parent / "fixtures" / "alerts"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_detect_alertmanager_source():
    payload = _load("alertmanager_firing.json")
    assert detect_source(payload) == "alertmanager"


def test_normalize_alertmanager_contract():
    alerts = normalize_payload(_load("alertmanager_firing.json"))
    assert len(alerts) == 2
    assert alerts[0].source == "alertmanager"
    assert alerts[0].alertname == "KubePodCrashLooping"
    assert alerts[0].fingerprint == "fp-crash-1"
    assert alerts[0].labels["namespace"] == "payments"
    assert alerts[0].severity == "critical"
    assert alerts[0].status == "firing"
    assert alerts[0].annotations["summary"]


def test_noisy_batch_dedupes_to_one_incident():
    result = ingest_alerts(_load("alertmanager_noisy.json"))
    incident = result.incident
    assert incident.alert_count == 5
    assert incident.unique_fingerprints == 2
    assert incident.suppressed_count == 3
    assert result.noise_reduction["raw_alerts"] == 5
    assert result.noise_reduction["clusters"] == 1
    assert result.noise_reduction["suppressed_duplicates"] == 3
    assert "HighCPU" in result.prompt
    assert incident.incident_id.startswith("inc-")
    # Samples keep unique fingerprints only
    fps = {a.fingerprint for a in incident.sample_alerts}
    assert fps == {"fp-cpu-a", "fp-cpu-b"}


def test_firing_batch_builds_agent_prompt_with_evidence():
    result = ingest_alert_file(FIXTURES / "alertmanager_firing.json")
    assert "KubePodCrashLooping" in result.prompt
    assert "payments" in result.prompt
    assert "incident_id=" in result.prompt
    assert "Sample evidence:" in result.prompt
    assert result.incident.status == "firing"
    assert result.incident.severity == "critical"
    assert len(result.incident.sample_alerts) == 2


def test_cluster_key_ignores_pod_instance_noise():
    alerts = normalize_payload(_load("alertmanager_firing.json"))
    keys = {cluster_key_for(a) for a in alerts}
    assert len(keys) == 1
    key = next(iter(keys))
    assert "alertname=KubePodCrashLooping" in key
    assert "namespace=payments" in key
    assert "pod=" not in key
    assert "instance=" not in key


def test_cloudwatch_thin_adapter():
    result = ingest_alerts(_load("cloudwatch_alarm.json"), source="cloudwatch")
    assert result.incident.source == "cloudwatch"
    assert result.incident.title == "prod-api-cpu-high"
    assert result.incident.status == "firing"
    assert "prod-api-cpu-high" in result.prompt
    assert detect_source(_load("cloudwatch_alarm.json")) == "cloudwatch"


def test_tencent_thin_adapter():
    result = ingest_alerts(_load("tencent_alarm.json"))
    assert result.incident.source == "tencent"
    assert result.incident.title == "CVM-CPU-High"
    assert result.incident.labels.get("region") == "ap-test-1"
    assert result.noise_reduction["raw_alerts"] == 1


def test_empty_payload_is_stable():
    result = ingest_alerts({})
    assert result.incident.alert_count == 0
    assert result.incident.incident_id == "inc-empty"
    assert "No alerts" in result.incident.summary or "empty" in result.prompt.lower()


def test_multi_cluster_merges_to_primary_by_severity():
    payload = {
        "version": "4",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "DiskWarn", "namespace": "a", "severity": "warning"},
                "annotations": {"summary": "disk warn"},
                "fingerprint": "d1",
            },
            {
                "status": "firing",
                "labels": {"alertname": "OOMKill", "namespace": "b", "severity": "critical"},
                "annotations": {"summary": "oom"},
                "fingerprint": "o1",
            },
        ],
    }
    result = ingest_alerts(payload)
    assert result.incident.title == "OOMKill"
    assert result.noise_reduction["clusters"] == 2
    assert result.noise_reduction["secondary_clusters"] == 1


def test_webhook_server_post_contract():
    httpd = AlertWebhookServer(("127.0.0.1", 0))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = httpd.server_address
        conn = HTTPConnection(host, port, timeout=5)
        body = json.dumps(_load("alertmanager_noisy.json")).encode("utf-8")
        conn.request(
            "POST",
            "/webhook/alerts",
            body=body,
            headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
        )
        resp = conn.getresponse()
        raw = resp.read()
        assert resp.status == 200
        data = json.loads(raw.decode("utf-8"))
        assert data["ok"] is True
        assert data["incident"]["unique_fingerprints"] == 2
        assert data["noise_reduction"]["suppressed_duplicates"] == 3
        assert "HighCPU" in data["prompt"]
        conn.close()

        conn = HTTPConnection(host, port, timeout=5)
        conn.request("GET", "/healthz")
        health = conn.getresponse()
        assert health.status == 200
        assert json.loads(health.read().decode("utf-8"))["ok"] is True
        conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_cli_ingest_alerts(capsys):
    path = FIXTURES / "alertmanager_noisy.json"
    code = main(["--ingest-alerts", str(path), "--json"])
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["incident"]["alert_count"] == 5
    assert out["incident"]["unique_fingerprints"] == 2
    assert out["noise_reduction"]["suppressed_duplicates"] == 3


def test_cluster_alerts_sample_limit():
    alerts = normalize_payload(_load("alertmanager_noisy.json"))
    # Expand unique fingerprints artificially by renaming
    expanded = []
    for i in range(8):
        base = alerts[i % len(alerts)]
        expanded.append(
            type(base)(
                fingerprint=f"fp-extra-{i}",
                alertname=base.alertname,
                status=base.status,
                severity=base.severity,
                labels=dict(base.labels),
                annotations=dict(base.annotations),
                starts_at=base.starts_at,
                ends_at=base.ends_at,
                source=base.source,
            )
        )
    incidents = cluster_alerts(expanded, sample_limit=3)
    assert len(incidents) == 1
    assert len(incidents[0].sample_alerts) == 3
    assert incidents[0].unique_fingerprints == 8
