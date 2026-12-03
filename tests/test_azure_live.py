"""Unit tests for live Azure read path — mocked SDK clients, no real Azure."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aiops_agent.adapters.azure import AzureAdapter, force_azure_stub_mode
from aiops_agent.adapters.base import ActionRisk, CloudAction
from aiops_agent.risk.gate import RiskDecision, assess_risk


def _alert(name: str = "disk-pressure", severity: str = "Sev2", state: str = "Fired"):
    essentials = SimpleNamespace(
        alert_rule=name,
        severity=severity,
        monitor_condition=state,
        alert_state=state,
        signal_type="Metric",
        target_resource="/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/app-vm",
        monitor_service="Platform",
    )
    return SimpleNamespace(
        name=name,
        id=f"/subscriptions/sub/providers/Microsoft.AlertsManagement/alerts/{name}",
        properties=SimpleNamespace(essentials=essentials),
    )


def _vm(name: str = "app-vm"):
    return SimpleNamespace(
        name=name,
        id=f"/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/{name}",
        location="eastus",
        hardware_profile=SimpleNamespace(vm_size="Standard_D2s_v3"),
        provisioning_state="Succeeded",
    )


def _aks(name: str = "demo-aks"):
    return SimpleNamespace(
        name=name,
        id=f"/subscriptions/sub/resourceGroups/rg/providers/Microsoft.ContainerService/managedClusters/{name}",
        location="eastus",
        kubernetes_version="1.29.0",
        provisioning_state="Succeeded",
        power_state=SimpleNamespace(code="Running"),
        fqdn=f"{name}.eastus.azmk8s.local",
        node_resource_group=f"MC_rg_{name}_eastus",
    )


@pytest.fixture
def mock_clients():
    alerts = MagicMock()
    monitor = MagicMock()
    compute = MagicMock()
    containerservice = MagicMock()

    alerts.alerts.get_all.return_value = [_alert()]
    monitor.metrics.list.return_value = SimpleNamespace(
        value=[
            SimpleNamespace(
                timeseries=[
                    SimpleNamespace(
                        data=[
                            SimpleNamespace(
                                time_stamp=datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
                                average=55.5,
                                total=None,
                                maximum=None,
                                minimum=None,
                            )
                        ]
                    )
                ]
            )
        ]
    )
    compute.virtual_machines.list_all.return_value = [_vm()]
    containerservice.managed_clusters.list.return_value = [_aks()]
    containerservice.managed_clusters.get.return_value = _aks("prod-aks")

    return {
        "alerts": alerts,
        "monitor": monitor,
        "compute": compute,
        "containerservice": containerservice,
    }


@pytest.fixture
def live_adapter(mock_clients, monkeypatch):
    monkeypatch.setenv("AIOPS_AZURE_MODE", "live")
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub-test")
    return AzureAdapter(
        alerts=mock_clients["alerts"],
        monitor=mock_clients["monitor"],
        compute=mock_clients["compute"],
        containerservice=mock_clients["containerservice"],
        subscription_id="sub-test",
    )


def test_live_list_alerts(live_adapter, mock_clients):
    action = CloudAction(name="list_alerts", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is False
    assert result.data["mode"] == "live"
    assert result.data["alerts"][0]["name"] == "disk-pressure"
    assert result.data["alerts"][0]["severity"] == "Sev2"
    mock_clients["alerts"].alerts.get_all.assert_called_once()


def test_live_get_metrics(live_adapter, mock_clients):
    action = CloudAction(
        name="get_metrics",
        risk=ActionRisk.READ,
        params={
            "resource_id": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/app-vm",
            "metric": "Percentage CPU",
            "hours": 1,
        },
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["metric"] == "Percentage CPU"
    assert result.data["value"] == 55.5
    assert result.data["datapoints"][0]["average"] == 55.5
    mock_clients["monitor"].metrics.list.assert_called_once()


def test_live_list_vms(live_adapter, mock_clients):
    action = CloudAction(name="list_vms", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["vms"][0]["name"] == "app-vm"
    assert result.data["vms"][0]["resource_group"] == "rg"
    mock_clients["compute"].virtual_machines.list_all.assert_called_once()


def test_live_list_aks_clusters(live_adapter, mock_clients):
    action = CloudAction(name="list_aks_clusters", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["clusters"][0]["name"] == "demo-aks"
    mock_clients["containerservice"].managed_clusters.list.assert_called_once()


def test_live_describe_aks_cluster(live_adapter, mock_clients):
    action = CloudAction(
        name="describe_aks_cluster",
        risk=ActionRisk.READ,
        params={"resource_group": "rg", "name": "prod-aks"},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["name"] == "prod-aks"
    assert result.data["kubernetes_version"] == "1.29.0"
    mock_clients["containerservice"].managed_clusters.get.assert_called_once_with("rg", "prod-aks")


def test_mutating_never_hits_live_api(live_adapter, mock_clients):
    action = CloudAction(
        name="restart_vm",
        risk=ActionRisk.HIGH,
        mutating=True,
        params={"resource_group": "rg", "vm_name": "app-vm"},
    )
    result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is True
    assert result.data["mode"] == "stub"
    mock_clients["compute"].virtual_machines.list_all.assert_not_called()


def test_force_stub_mode_overrides_injected_clients(live_adapter, mock_clients):
    action = CloudAction(name="list_alerts", risk=ActionRisk.READ, params={})
    with force_azure_stub_mode():
        result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is True
    assert result.data["mode"] == "stub"
    mock_clients["alerts"].alerts.get_all.assert_not_called()


def test_stub_without_credentials(monkeypatch):
    monkeypatch.delenv("AZURE_CLIENT_ID", raising=False)
    monkeypatch.delenv("AZURE_SUBSCRIPTION_ID", raising=False)
    monkeypatch.delenv("AZURE_TENANT_ID", raising=False)
    monkeypatch.setenv("AIOPS_AZURE_MODE", "stub")
    adapter = AzureAdapter()
    action = CloudAction(name="list_alerts", risk=ActionRisk.READ, params={})
    result = adapter.execute(action)
    assert result.ok and result.stub
    assert result.data["mode"] == "stub"


def test_live_api_error_surfaces(live_adapter, mock_clients):
    mock_clients["alerts"].alerts.get_all.side_effect = RuntimeError("AuthorizationFailed")
    action = CloudAction(name="list_alerts", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert not result.ok
    assert result.stub is False
    assert "AuthorizationFailed" in (result.error or "")


def test_new_read_actions_are_whitelisted():
    for name in ("list_vms", "list_aks_clusters", "describe_aks_cluster"):
        verdict = assess_risk(CloudAction(name=name, risk=ActionRisk.READ))
        assert verdict.decision == RiskDecision.EXECUTE, name


def test_catalog_includes_new_reads():
    names = {a.name for a in AzureAdapter().list_actions()}
    assert {
        "list_alerts",
        "get_metrics",
        "list_vms",
        "list_aks_clusters",
        "describe_aks_cluster",
        "restart_vm",
        "scale_app_service",
    } <= names


def test_secrets_not_in_result_payload(live_adapter, monkeypatch):
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "azure_secret_should_not_leak")
    monkeypatch.setenv("AZURE_CLIENT_ID", "client-id-should-not-leak")
    action = CloudAction(name="list_alerts", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    blob = str(result.data) + str(result.evidence) + str(result.error)
    assert "azure_secret_should_not_leak" not in blob
    assert "client-id-should-not-leak" not in blob
