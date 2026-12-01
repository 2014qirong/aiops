"""Unit tests for live AWS read path — mocked boto3 clients, no real AWS."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from aiops_agent.adapters.aws import AWSAdapter, force_aws_stub_mode
from aiops_agent.adapters.base import ActionRisk, CloudAction
from aiops_agent.risk.gate import RiskDecision, assess_risk


@pytest.fixture
def mock_clients():
    cloudwatch = MagicMock()
    ec2 = MagicMock()
    eks = MagicMock()
    elbv2 = MagicMock()

    cloudwatch.describe_alarms.return_value = {
        "MetricAlarms": [
            {
                "AlarmName": "cpu-high",
                "StateValue": "ALARM",
                "Namespace": "AWS/EC2",
                "MetricName": "CPUUtilization",
            }
        ],
        "CompositeAlarms": [],
    }
    cloudwatch.get_metric_statistics.return_value = {
        "Datapoints": [
            {
                "Timestamp": datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc),
                "Average": 42.5,
                "Unit": "Percent",
            }
        ]
    }

    # Prefer non-paginator path in tests: make get_paginator fail so describe_instances is used.
    ec2.get_paginator.side_effect = AttributeError("no paginator in mock")
    ec2.describe_instances.return_value = {
        "Reservations": [
            {
                "Instances": [
                    {
                        "InstanceId": "i-abc",
                        "InstanceType": "t3.small",
                        "State": {"Name": "running"},
                        "Placement": {"AvailabilityZone": "us-east-1a"},
                        "PrivateIpAddress": "10.0.0.5",
                        "PublicIpAddress": None,
                        "Tags": [{"Key": "Name", "Value": "api"}],
                    }
                ]
            }
        ]
    }

    eks.list_clusters.return_value = {"clusters": ["prod-eks", "dev-eks"]}
    eks.describe_cluster.return_value = {
        "cluster": {
            "name": "prod-eks",
            "status": "ACTIVE",
            "version": "1.29",
            "endpoint": "https://eks.example",
            "arn": "arn:aws:eks:us-east-1:123:cluster/prod-eks",
            "platformVersion": "eks.5",
        }
    }

    elbv2.describe_load_balancers.return_value = {
        "LoadBalancers": [
            {
                "LoadBalancerName": "demo-alb",
                "LoadBalancerArn": "arn:aws:elasticloadbalancing:us-east-1:123:loadbalancer/app/demo-alb/x",
                "Type": "application",
                "Scheme": "internet-facing",
                "State": {"Code": "active"},
                "DNSName": "demo-alb.example",
                "VpcId": "vpc-1",
            }
        ]
    }

    return {
        "cloudwatch": cloudwatch,
        "ec2": ec2,
        "eks": eks,
        "elbv2": elbv2,
    }


@pytest.fixture
def live_adapter(mock_clients, monkeypatch):
    monkeypatch.setenv("AIOPS_AWS_MODE", "live")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    return AWSAdapter(clients=mock_clients)


def test_live_describe_alarms(live_adapter, mock_clients):
    action = CloudAction(name="describe_alarms", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is False
    assert result.data["mode"] == "live"
    assert result.data["alarms"][0]["name"] == "cpu-high"
    assert result.data["alarms"][0]["state"] == "ALARM"
    mock_clients["cloudwatch"].describe_alarms.assert_called_once()


def test_live_get_metric_stats_bounded(live_adapter, mock_clients):
    action = CloudAction(
        name="get_metric_stats",
        risk=ActionRisk.READ,
        params={"namespace": "AWS/EC2", "metric": "CPUUtilization", "hours": 1},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["metric"] == "CPUUtilization"
    assert result.data["datapoints"][0]["average"] == 42.5
    mock_clients["cloudwatch"].get_metric_statistics.assert_called_once()
    kwargs = mock_clients["cloudwatch"].get_metric_statistics.call_args.kwargs
    assert kwargs["Period"] == 300
    assert kwargs["Statistics"] == ["Average"]


def test_live_describe_instances(live_adapter, mock_clients):
    action = CloudAction(name="describe_instances", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["instances"][0]["instance_id"] == "i-abc"
    assert result.data["instances"][0]["name"] == "api"
    mock_clients["ec2"].describe_instances.assert_called_once()


def test_live_list_eks_clusters(live_adapter, mock_clients):
    action = CloudAction(name="list_eks_clusters", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["clusters"] == ["prod-eks", "dev-eks"]
    mock_clients["eks"].list_clusters.assert_called_once()


def test_live_describe_eks_cluster(live_adapter, mock_clients):
    action = CloudAction(
        name="describe_eks_cluster",
        risk=ActionRisk.READ,
        params={"name": "prod-eks"},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["status"] == "ACTIVE"
    assert result.data["version"] == "1.29"
    mock_clients["eks"].describe_cluster.assert_called_once_with(name="prod-eks")


def test_live_describe_load_balancers(live_adapter, mock_clients):
    action = CloudAction(name="describe_load_balancers", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["load_balancers"][0]["name"] == "demo-alb"
    assert result.data["load_balancers"][0]["type"] == "application"
    mock_clients["elbv2"].describe_load_balancers.assert_called_once()


def test_mutating_never_hits_live_api(live_adapter, mock_clients):
    action = CloudAction(
        name="scale_asg",
        risk=ActionRisk.HIGH,
        mutating=True,
        params={"asg": "web-asg", "desired": 3},
    )
    result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is True
    assert result.data["mode"] == "stub"
    # No autoscaling client was injected / called.
    assert "autoscaling" not in mock_clients
    assert "ecs" not in mock_clients


def test_force_stub_mode_overrides_injected_clients(live_adapter, mock_clients):
    action = CloudAction(name="describe_alarms", risk=ActionRisk.READ, params={})
    with force_aws_stub_mode():
        result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is True
    assert result.data["mode"] == "stub"
    assert result.data["alarms"][0]["name"] == "cpu-high"
    mock_clients["cloudwatch"].describe_alarms.assert_not_called()


def test_stub_without_credentials(monkeypatch):
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_WEB_IDENTITY_TOKEN_FILE", raising=False)
    monkeypatch.setenv("AIOPS_AWS_MODE", "stub")
    adapter = AWSAdapter()
    action = CloudAction(name="describe_instances", risk=ActionRisk.READ, params={})
    result = adapter.execute(action)
    assert result.ok and result.stub
    assert result.data["mode"] == "stub"


def test_live_api_error_surfaces(live_adapter, mock_clients):
    mock_clients["ec2"].describe_instances.side_effect = RuntimeError("AccessDenied")
    action = CloudAction(name="describe_instances", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert not result.ok
    assert result.stub is False
    assert "AccessDenied" in (result.error or "")


def test_new_read_actions_are_whitelisted():
    for name in (
        "describe_instances",
        "list_eks_clusters",
        "describe_eks_cluster",
        "describe_load_balancers",
    ):
        verdict = assess_risk(CloudAction(name=name, risk=ActionRisk.READ))
        assert verdict.decision == RiskDecision.EXECUTE, name


def test_catalog_includes_new_reads():
    names = {a.name for a in AWSAdapter().list_actions()}
    assert {
        "describe_alarms",
        "get_metric_stats",
        "describe_instances",
        "list_eks_clusters",
        "describe_eks_cluster",
        "describe_load_balancers",
        "restart_ecs_service",
        "scale_asg",
    } <= names


def test_secrets_not_in_result_payload(live_adapter, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIA_TEST_SHOULD_NOT_LEAK")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret_should_not_leak")
    action = CloudAction(name="describe_alarms", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    blob = str(result.data) + str(result.evidence) + str(result.error)
    assert "AKIA_TEST_SHOULD_NOT_LEAK" not in blob
    assert "secret_should_not_leak" not in blob
