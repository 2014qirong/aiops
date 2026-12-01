"""Unit tests for Tencent Cloud live read path — mocked SDK clients, no real keys."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aiops_agent.adapters.base import ActionRisk, CloudAction
from aiops_agent.adapters.tencent import TencentAdapter, force_tencent_stub_mode
from aiops_agent.risk.gate import RiskDecision, assess_risk


def _cvm_instance(instance_id: str = "ins-abc", state: str = "RUNNING"):
    return SimpleNamespace(
        InstanceId=instance_id,
        InstanceName="api",
        InstanceState=state,
        InstanceType="S5.MEDIUM4",
        Placement=SimpleNamespace(Zone="ap-guangzhou-1"),
        PrivateIpAddresses=["10.0.0.8"],
        PublicIpAddresses=[],
        CPU=2,
        Memory=4,
    )


def _tke_cluster(cluster_id: str = "cls-abc"):
    return SimpleNamespace(
        ClusterId=cluster_id,
        ClusterName="prod-tke",
        ClusterType="MANAGED_CLUSTER",
        ClusterStatus="Running",
        ClusterVersion="1.28.3",
        ClusterOs="tlinux",
        ClusterDescription="demo",
    )


def _alarm():
    return SimpleNamespace(
        AlarmId="alarm-1",
        AlarmStatus="ALARM",
        AlarmType="METRIC",
        Content="CPU high",
        FirstOccurTime="2026-12-01T00:00:00+08:00",
        LastOccurTime="2026-12-01T00:10:00+08:00",
        ProjectId=0,
        MonitorType="MT_QCE",
        Namespace="QCE/CVM",
        MetricName="CPUUsage",
    )


@pytest.fixture
def mock_clients():
    cvm = MagicMock()
    tke = MagicMock()
    monitor = MagicMock()
    cvm.DescribeInstances.return_value = SimpleNamespace(
        TotalCount=1, InstanceSet=[_cvm_instance()]
    )
    cvm.DescribeRegions.return_value = SimpleNamespace(
        TotalCount=1,
        RegionSet=[
            SimpleNamespace(
                Region="ap-guangzhou",
                RegionName="华南地区(广州)",
                RegionState="AVAILABLE",
            )
        ],
    )
    cvm.DescribeZones.return_value = SimpleNamespace(
        TotalCount=1,
        ZoneSet=[
            SimpleNamespace(
                Zone="ap-guangzhou-1",
                ZoneName="广州一区",
                ZoneId="100001",
                ZoneState="AVAILABLE",
            )
        ],
    )
    tke.DescribeClusters.return_value = SimpleNamespace(
        TotalCount=1, Clusters=[_tke_cluster()]
    )
    monitor.GetMonitorData.return_value = SimpleNamespace(
        StartTime="2026-12-01T00:00:00+08:00",
        EndTime="2026-12-01T01:00:00+08:00",
        DataPoints=[
            SimpleNamespace(
                Dimensions=[SimpleNamespace(Name="InstanceId", Value="ins-abc")],
                Timestamps=[1, 2],
                Values=[10.0, 20.0],
            )
        ],
    )
    monitor.DescribeAlarmHistories.return_value = SimpleNamespace(
        TotalCount=1, Histories=[_alarm()]
    )
    return cvm, tke, monitor


@pytest.fixture
def live_adapter(mock_clients, monkeypatch):
    cvm, tke, monitor = mock_clients
    monkeypatch.setenv("AIOPS_TENCENT_MODE", "live")
    return TencentAdapter(cvm=cvm, tke=tke, monitor=monitor, region="ap-guangzhou")


def test_live_describe_instances(live_adapter, mock_clients):
    cvm, _, _ = mock_clients
    action = CloudAction(
        name="describe_instances",
        risk=ActionRisk.READ,
        params={"region": "ap-guangzhou", "limit": 10},
    )
    result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is False
    assert result.data["mode"] == "live"
    assert result.data["instances"][0]["instance_id"] == "ins-abc"
    cvm.DescribeInstances.assert_called_once()


def test_live_describe_instance(live_adapter):
    action = CloudAction(
        name="describe_instance",
        risk=ActionRisk.READ,
        params={"region": "ap-guangzhou", "instance_id": "ins-abc"},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["instance"]["instance_id"] == "ins-abc"


def test_live_list_clusters(live_adapter, mock_clients):
    _, tke, _ = mock_clients
    action = CloudAction(
        name="list_clusters",
        risk=ActionRisk.READ,
        params={"region": "ap-guangzhou"},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["clusters"][0]["cluster_id"] == "cls-abc"
    tke.DescribeClusters.assert_called_once()


def test_live_describe_cluster(live_adapter):
    action = CloudAction(
        name="describe_cluster",
        risk=ActionRisk.READ,
        params={"region": "ap-guangzhou", "cluster_id": "cls-abc"},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["cluster"]["cluster_name"] == "prod-tke"


def test_live_get_monitor_data(live_adapter, mock_clients):
    _, _, monitor = mock_clients
    action = CloudAction(
        name="get_monitor_data",
        risk=ActionRisk.READ,
        params={"region": "ap-guangzhou", "metric": "CPUUsage"},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["datapoints"][0]["values"] == [10.0, 20.0]
    monitor.GetMonitorData.assert_called_once()


def test_live_describe_alarms(live_adapter):
    action = CloudAction(
        name="describe_alarms",
        risk=ActionRisk.READ,
        params={"region": "ap-guangzhou"},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["alarms"][0]["alarm_id"] == "alarm-1"


def test_live_list_regions(live_adapter):
    action = CloudAction(name="list_regions", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["regions"][0]["region"] == "ap-guangzhou"


def test_live_list_zones(live_adapter):
    action = CloudAction(
        name="list_zones",
        risk=ActionRisk.READ,
        params={"region": "ap-guangzhou"},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["zones"][0]["zone"] == "ap-guangzhou-1"


def test_force_stub_mode_overrides_injected_clients(live_adapter, mock_clients):
    cvm, _, _ = mock_clients
    action = CloudAction(name="describe_instances", risk=ActionRisk.READ, params={})
    with force_tencent_stub_mode():
        result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is True
    assert result.data["mode"] == "stub"
    assert result.data["instances"][0]["instance_id"] == "ins-stub0001"
    cvm.DescribeInstances.assert_not_called()


def test_stub_without_credentials(monkeypatch):
    monkeypatch.delenv("TENCENTCLOUD_SECRET_ID", raising=False)
    monkeypatch.delenv("TENCENTCLOUD_SECRET_KEY", raising=False)
    monkeypatch.setenv("AIOPS_TENCENT_MODE", "stub")
    adapter = TencentAdapter()
    action = CloudAction(name="list_clusters", risk=ActionRisk.READ, params={})
    result = adapter.execute(action)
    assert result.ok and result.stub
    assert result.data["mode"] == "stub"


def test_live_api_error_surfaces(live_adapter, mock_clients):
    cvm, _, _ = mock_clients
    cvm.DescribeInstances.side_effect = RuntimeError("AuthFailure")
    action = CloudAction(name="describe_instances", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert not result.ok
    assert result.stub is False
    assert "AuthFailure" in (result.error or "")


def test_mutating_refused():
    adapter = TencentAdapter()
    action = CloudAction(
        name="reboot_instance",
        risk=ActionRisk.HIGH,
        mutating=True,
        params={"instance_id": "ins-x"},
    )
    result = adapter.execute(action)
    assert not result.ok
    assert result.stub is True
    assert "read-only" in (result.error or "")


def test_read_actions_are_whitelisted():
    for name in (
        "describe_instances",
        "describe_instance",
        "list_clusters",
        "describe_cluster",
        "get_monitor_data",
        "describe_alarms",
        "list_regions",
        "list_zones",
    ):
        verdict = assess_risk(CloudAction(name=name, risk=ActionRisk.READ))
        assert verdict.decision == RiskDecision.EXECUTE, name


def test_catalog_includes_tencent_reads():
    names = {a.name for a in TencentAdapter().list_actions()}
    assert {
        "describe_instances",
        "describe_instance",
        "list_clusters",
        "describe_cluster",
        "get_monitor_data",
        "describe_alarms",
        "list_regions",
        "list_zones",
    } <= names


def test_available_requires_both_secrets(monkeypatch):
    monkeypatch.delenv("TENCENTCLOUD_SECRET_ID", raising=False)
    monkeypatch.delenv("TENCENTCLOUD_SECRET_KEY", raising=False)
    assert TencentAdapter().available() is False
    monkeypatch.setenv("TENCENTCLOUD_SECRET_ID", "AKID_test")
    assert TencentAdapter().available() is False
    monkeypatch.setenv("TENCENTCLOUD_SECRET_KEY", "secret_test")
    assert TencentAdapter().available() is True
