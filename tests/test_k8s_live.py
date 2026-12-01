"""Unit tests for live K8s read path — mocked kubernetes client, no real cluster."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aiops_agent.adapters.base import ActionRisk, CloudAction
from aiops_agent.adapters.k8s import K8sAdapter, force_k8s_stub_mode
from aiops_agent.risk.gate import RiskDecision, assess_risk


def _meta(name: str, namespace: str = "default", labels: dict | None = None):
    return SimpleNamespace(name=name, namespace=namespace, labels=labels or {})


def _pod(name: str, phase: str = "Running", restarts: int = 0, waiting: str | None = None):
    waiting_state = SimpleNamespace(reason=waiting) if waiting else None
    state = SimpleNamespace(waiting=waiting_state)
    cs = SimpleNamespace(restart_count=restarts, state=state)
    return SimpleNamespace(
        metadata=_meta(name),
        status=SimpleNamespace(phase=phase, container_statuses=[cs]),
        spec=SimpleNamespace(node_name="node-1"),
    )


def _deployment(name: str, desired: int = 2, ready: int = 1):
    return SimpleNamespace(
        metadata=_meta(name, labels={"app": name}),
        spec=SimpleNamespace(
            replicas=desired,
            selector=SimpleNamespace(match_labels={"app": name}),
        ),
        status=SimpleNamespace(
            ready_replicas=ready,
            available_replicas=ready,
            unavailable_replicas=max(desired - ready, 0),
        ),
    )


def _service(name: str):
    port = SimpleNamespace(name="http", port=80, target_port=8080, protocol="TCP")
    return SimpleNamespace(
        metadata=_meta(name),
        spec=SimpleNamespace(type="ClusterIP", cluster_ip="10.0.0.10", ports=[port]),
    )


def _node(name: str = "node-1"):
    cond = SimpleNamespace(type="Ready", status="True")
    return SimpleNamespace(
        metadata=_meta(name, namespace="", labels={"kubernetes.io/hostname": name}),
        status=SimpleNamespace(conditions=[cond]),
    )


def _event(reason: str = "BackOff", etype: str = "Warning"):
    return SimpleNamespace(
        type=etype,
        reason=reason,
        message="Back-off restarting failed container",
        count=3,
        last_timestamp="2026-12-01T00:00:00Z",
        involved_object=SimpleNamespace(kind="Pod", name="api-7d9f"),
    )


def _namespace(name: str):
    return SimpleNamespace(
        metadata=_meta(name, namespace=""),
        status=SimpleNamespace(phase="Active"),
    )


@pytest.fixture
def mock_clients():
    core = MagicMock()
    apps = MagicMock()
    core.list_namespaced_pod.return_value = SimpleNamespace(
        items=[_pod("api-a", phase="Running", restarts=0), _pod("api-b", waiting="CrashLoopBackOff", restarts=5)]
    )
    apps.list_namespaced_deployment.return_value = SimpleNamespace(items=[_deployment("api")])
    apps.read_namespaced_deployment.return_value = _deployment("api", desired=3, ready=2)
    core.list_namespaced_service.return_value = SimpleNamespace(items=[_service("api")])
    core.list_node.return_value = SimpleNamespace(items=[_node()])
    core.list_namespaced_event.return_value = SimpleNamespace(items=[_event()])
    core.read_namespaced_pod_log.return_value = "line1\nline2\nline3"
    core.list_namespace.return_value = SimpleNamespace(
        items=[_namespace("default"), _namespace("kube-system")]
    )
    return core, apps


@pytest.fixture
def live_adapter(mock_clients, monkeypatch):
    core, apps = mock_clients
    monkeypatch.setenv("AIOPS_K8S_MODE", "live")
    return K8sAdapter(core_v1=core, apps_v1=apps)


def test_live_get_pods(live_adapter, mock_clients):
    core, _ = mock_clients
    action = CloudAction(name="get_pods", risk=ActionRisk.READ, params={"namespace": "prod"})
    result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is False
    assert result.data["mode"] == "live"
    assert result.data["namespace"] == "prod"
    assert len(result.data["pods"]) == 2
    assert result.data["pods"][1]["status"] == "CrashLoopBackOff"
    core.list_namespaced_pod.assert_called_once_with(namespace="prod")


def test_live_get_deployments(live_adapter):
    action = CloudAction(name="get_deployments", risk=ActionRisk.READ, params={"namespace": "default"})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["deployments"][0]["name"] == "api"
    assert result.data["deployments"][0]["replicas"]["desired"] == 2


def test_live_describe_deployment(live_adapter, mock_clients):
    _, apps = mock_clients
    action = CloudAction(
        name="describe_deployment",
        risk=ActionRisk.LOW,
        params={"namespace": "default", "name": "api"},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["replicas"]["desired"] == 3
    apps.read_namespaced_deployment.assert_called_once_with(name="api", namespace="default")


def test_live_get_services(live_adapter):
    action = CloudAction(name="get_services", risk=ActionRisk.READ, params={"namespace": "default"})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["services"][0]["type"] == "ClusterIP"


def test_live_get_nodes(live_adapter):
    action = CloudAction(name="get_nodes", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["nodes"][0]["ready"] == "True"


def test_live_get_events(live_adapter):
    action = CloudAction(name="get_events", risk=ActionRisk.READ, params={"namespace": "default"})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["events"][0]["reason"] == "BackOff"
    assert result.data["events"][0]["object"] == "pod/api-7d9f"


def test_live_get_logs_bounded(live_adapter, mock_clients):
    core, _ = mock_clients
    action = CloudAction(
        name="get_logs",
        risk=ActionRisk.READ,
        params={"namespace": "default", "name": "api-a", "tail_lines": 9999},
    )
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    assert result.data["line_count"] == 3
    assert result.data["tail_lines"] == 500  # capped
    core.read_namespaced_pod_log.assert_called_once()
    kwargs = core.read_namespaced_pod_log.call_args.kwargs
    assert kwargs["tail_lines"] == 500


def test_live_list_namespaces(live_adapter):
    action = CloudAction(name="list_namespaces", risk=ActionRisk.READ, params={})
    result = live_adapter.execute(action)
    assert result.ok and not result.stub
    names = [n["name"] for n in result.data["namespaces"]]
    assert names == ["default", "kube-system"]


def test_mutating_never_hits_live_api(live_adapter, mock_clients):
    core, apps = mock_clients
    action = CloudAction(
        name="delete_pod",
        risk=ActionRisk.HIGH,
        mutating=True,
        params={"namespace": "default", "name": "api-a"},
    )
    result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is True
    assert result.data["mode"] == "stub"
    core.delete_namespaced_pod.assert_not_called()
    apps.patch_namespaced_deployment.assert_not_called()


def test_force_stub_mode_overrides_injected_clients(live_adapter, mock_clients):
    core, _ = mock_clients
    action = CloudAction(name="get_pods", risk=ActionRisk.READ, params={"namespace": "default"})
    with force_k8s_stub_mode():
        result = live_adapter.execute(action)
    assert result.ok
    assert result.stub is True
    assert result.data["mode"] == "stub"
    assert result.data["pods"][0]["name"] == "api-7d9f"
    core.list_namespaced_pod.assert_not_called()


def test_stub_without_credentials(monkeypatch):
    monkeypatch.delenv("KUBECONFIG", raising=False)
    monkeypatch.setenv("AIOPS_K8S_MODE", "stub")
    adapter = K8sAdapter()
    # Even if available() is True on the host, forced stub wins.
    action = CloudAction(name="get_pods", risk=ActionRisk.READ, params={"namespace": "default"})
    result = adapter.execute(action)
    assert result.ok and result.stub
    assert result.data["mode"] == "stub"


def test_live_api_error_surfaces(live_adapter, mock_clients):
    core, _ = mock_clients
    core.list_namespaced_pod.side_effect = RuntimeError("forbidden")
    action = CloudAction(name="get_pods", risk=ActionRisk.READ, params={"namespace": "default"})
    result = live_adapter.execute(action)
    assert not result.ok
    assert result.stub is False
    assert "forbidden" in (result.error or "")


def test_new_read_actions_are_whitelisted():
    for name in (
        "get_deployments",
        "get_services",
        "get_nodes",
        "get_logs",
        "list_namespaces",
    ):
        verdict = assess_risk(CloudAction(name=name, risk=ActionRisk.READ))
        assert verdict.decision == RiskDecision.EXECUTE, name


def test_catalog_includes_new_reads():
    names = {a.name for a in K8sAdapter().list_actions()}
    assert {
        "get_pods",
        "get_deployments",
        "get_services",
        "get_nodes",
        "get_events",
        "get_logs",
        "list_namespaces",
        "describe_deployment",
    } <= names
