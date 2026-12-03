"""Unit tests for live GCP read path — mocked SDK clients, no real GCP."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aiops_agent.adapters.base import ActionRisk, CloudAction
from aiops_agent.adapters.gcp import GCPAdapter, force_gcp_stub_mode
from aiops_agent.risk.gate import RiskDecision, assess_risk


def _policy(name: str = "latency-slo", enabled: bool = True):
    return SimpleNamespace(
        display_name=name,
        name=f"projects/demo/alertPolicies/{name}",
        enabled=SimpleNamespace(value=enabled),
        documentation=SimpleNamespace(subject="P2", content="latency"),
    )


def _point(value: float = 0.42):
    return SimpleNamespace(
        value=SimpleNamespace(double_value=value, int64_value=None),
        interval=SimpleNamespace(end_time=SimpleNamespace(rfc3339=lambda: "2026-12-01T00:00:00Z")),
    )


def _series():
    return SimpleNamespace(
        resource=SimpleNamespace(type="gce_instance"),
        points=[_point(0.42), _point(0.55)],
    )


def _instance(name: str = "api-1"):
    return SimpleNamespace(
        name=name,
        status="RUNNING",
        machine_type="zones/us-central1-a/machineTypes/e2-medium",
        id=1234567890,
    )


def _cluster(name: str = "demo-gke", location: str = "us-central1"):
    return SimpleNamespace(
        name=name,
        location=location,
        status="RUNNING",
        current_master_version="1.29.0-gke.1",
        endpoint="10.0.0.1",
        network="default",
    )


@pytest.fixture
def mock_clients():
    alert_policies = MagicMock()
    monitoring = MagicMock()
    compute = MagicMock()
    container = MagicMock()

    alert_policies.list_alert_policies.return_value = [_policy()]
    monitoring.list_time_series.return_value = [_series()]
    compute.aggregated_list.return_value = [
        ("zones/us-central1-a", SimpleNamespace(instances=[_instance()])),
    ]
    container.list_clusters.return_value = SimpleNamespace(clusters=[_cluster()])
    container.get_cluster.return_value = _cluster("prod-gke", "us-central1-a")

    return {
        "alert_policies": alert_policies,
        "monitoring": monitoring,
        "compute": compute,
        "container": container,
    }


@pytest.fixture
def live_adapter(mock_clients, monkeypatch):
    monkeypatch.setenv("AIOPS_GCP_MODE", "live")
    monkeypatch.setenv("GCP_PROJECT", "demo-project")
    return GCPAdapter(
        alert_policies=mock_clients["alert_policies"],
        monitoring=mock_clients["monitoring"],
        compute=mock_clients["compute"],
        container=mock_clients["container"],
        project="demo-project",
    )


def test_live_list_incidents(live_adapter, mock_clients):
    action = CloudAction(name="list_incidents", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is False
    assert result.data["mode"] == "live"
    assert result.data["incidents"][0]["policy"] == "latency-slo"
    assert result.data["incidents"][0]["state"] == "open"
    mock_clients["alert_policies"].list_alert_policies.assert_called_once()


def test_live_query_timeseries(live_adapter, mock_clients):
    action = CloudAction(
        name="query_timeseries",
        risk=ActionRisk.READ,
        params={"metric": "compute.googleapis.com/instance/cpu/utilization", "hours": 1},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["metric"].endswith("cpu/utilization")
    assert result.data["points"][0]["value"] == 0.42
    mock_clients["monitoring"].list_time_series.assert_called_once()


def test_live_list_instances(live_adapter, mock_clients):
    action = CloudAction(name="list_instances", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["instances"][0]["name"] == "api-1"
    assert result.data["instances"][0]["zone"] == "us-central1-a"
    mock_clients["compute"].aggregated_list.assert_called_once()


def test_live_list_gke_clusters(live_adapter, mock_clients):
    action = CloudAction(name="list_gke_clusters", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["clusters"][0]["name"] == "demo-gke"
    mock_clients["container"].list_clusters.assert_called_once()


def test_live_describe_gke_cluster(live_adapter, mock_clients):
    action = CloudAction(
        name="describe_gke_cluster",
        risk=ActionRisk.READ,
        params={"location": "us-central1-a", "name": "prod-gke"},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["name"] == "prod-gke"
    assert result.data["status"] == "RUNNING"
    mock_clients["container"].get_cluster.assert_called_once()


def test_mutating_never_hits_live_api(live_adapter, mock_clients):
    action = CloudAction(
        name="resize_mig",
        risk=ActionRisk.HIGH,
        mutating=True,
        params={"mig": "web-mig", "size": 3},
    )
    result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is True
    assert result.data["mode"] == "stub"
    mock_clients["compute"].aggregated_list.assert_not_called()


def test_force_stub_mode_overrides_injected_clients(live_adapter, mock_clients):
    action = CloudAction(name="list_incidents", risk=ActionRisk.READ, params={})
    with force_gcp_stub_mode():
        result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is True
    assert result.data["mode"] == "stub"
    mock_clients["alert_policies"].list_alert_policies.assert_not_called()


def test_stub_without_credentials(monkeypatch):
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("GCLOUD_PROJECT", raising=False)
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.setenv("AIOPS_GCP_MODE", "stub")
    adapter = GCPAdapter()
    action = CloudAction(name="list_incidents", risk=ActionRisk.READ, params={})
    result = adapter.execute(action)
    assert result.ok and result.stub
    assert result.data["mode"] == "stub"


def test_live_api_error_surfaces(live_adapter, mock_clients):
    mock_clients["alert_policies"].list_alert_policies.side_effect = RuntimeError("PermissionDenied")
    action = CloudAction(name="list_incidents", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert not result.ok
    assert result.stub is False
    assert "PermissionDenied" in (result.error or "")


def test_new_read_actions_are_whitelisted():
    for name in ("list_instances", "list_gke_clusters", "describe_gke_cluster"):
        verdict = assess_risk(CloudAction(name=name, risk=ActionRisk.READ))
        assert verdict.decision == RiskDecision.EXECUTE, name


def test_catalog_includes_new_reads():
    names = {a.name for a in GCPAdapter().list_actions()}
    assert {
        "list_incidents",
        "query_timeseries",
        "list_instances",
        "list_gke_clusters",
        "describe_gke_cluster",
        "restart_gke_deployment",
        "resize_mig",
    } <= names


def test_secrets_not_in_result_payload(live_adapter, monkeypatch):
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/tmp/fake-gcp-key-should-not-leak.json")
    action = CloudAction(name="list_incidents", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    blob = str(result.data) + str(result.evidence) + str(result.error)
    assert "fake-gcp-key-should-not-leak" not in blob
