"""Azure provider adapter — live reads when credentials exist.

Write / mutate actions stay deterministic stubs in this release (HITL path only).
Force stub with ``AIOPS_AZURE_MODE=stub`` so CI / ``--eval`` / ``--shadow`` stay offline.
Never log secret values.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator

from aiops_agent.adapters.base import ActionResult, ActionRisk, CloudAction, CloudAdapter

_MAX_ALERT_ITEMS = 50
_MAX_VM_ITEMS = 100
_MAX_AKS_ITEMS = 50
_DEFAULT_METRIC_HOURS = 1
_MAX_METRIC_POINTS = 50


def _env_mode() -> str | None:
    raw = os.environ.get("AIOPS_AZURE_MODE", "").strip().lower()
    if raw in ("live", "stub"):
        return raw
    return None


def _subscription_id() -> str:
    return (os.environ.get("AZURE_SUBSCRIPTION_ID") or "").strip()


def _azure_sdk_importable() -> bool:
    try:
        import azure.identity  # noqa: F401
        import azure.mgmt.monitor  # noqa: F401
    except ImportError:
        return False
    return True


@contextmanager
def force_azure_stub_mode() -> Iterator[None]:
    """Temporarily force ``AIOPS_AZURE_MODE=stub`` (used by eval / shadow)."""
    previous = os.environ.get("AIOPS_AZURE_MODE")
    os.environ["AIOPS_AZURE_MODE"] = "stub"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("AIOPS_AZURE_MODE", None)
        else:
            os.environ["AIOPS_AZURE_MODE"] = previous


class AzureAdapter(CloudAdapter):
    provider = "azure"

    def __init__(
        self,
        *,
        credential: Any | None = None,
        monitor: Any | None = None,
        alerts: Any | None = None,
        compute: Any | None = None,
        containerservice: Any | None = None,
        subscription_id: str | None = None,
    ) -> None:
        """Optional clients enable unit tests without real Azure calls."""
        self._credential = credential
        self._monitor = monitor
        self._alerts = alerts
        self._compute = compute
        self._containerservice = containerservice
        self._subscription_override = subscription_id

    def available(self) -> bool:
        """True when common Azure credential / subscription env vars exist.

        Does not log or return secret values — only presence checks.
        """
        return bool(
            os.environ.get("AZURE_CLIENT_ID")
            or os.environ.get("AZURE_SUBSCRIPTION_ID")
            or os.environ.get("AZURE_TENANT_ID")
        )

    def resolve_mode(self) -> str:
        """Return ``live`` or ``stub``.

        - ``AIOPS_AZURE_MODE=stub`` → always stub
        - ``AIOPS_AZURE_MODE=live`` → live when credentials (or injected clients) exist
        - unset (auto) → live when credentials exist **and** Azure SDK is importable
          (or clients were injected); otherwise stub
        """
        forced = _env_mode()
        if forced == "stub":
            return "stub"
        if self._has_injected_clients():
            return "live"
        if forced == "live":
            return "live" if self.available() else "stub"
        if self.available() and _azure_sdk_importable():
            return "live"
        return "stub"

    def _has_injected_clients(self) -> bool:
        return any(
            x is not None
            for x in (
                self._credential,
                self._monitor,
                self._alerts,
                self._compute,
                self._containerservice,
            )
        )

    def _effective_subscription(self) -> str:
        return (self._subscription_override or _subscription_id() or "").strip()

    def list_actions(self) -> list[CloudAction]:
        return [
            CloudAction(
                name="list_alerts",
                risk=ActionRisk.READ,
                description="List Azure Monitor fired alerts",
                params={"max_records": _MAX_ALERT_ITEMS},
            ),
            CloudAction(
                name="get_metrics",
                risk=ActionRisk.READ,
                description="Query Azure Monitor metrics (bounded)",
                params={
                    "resource_id": "",
                    "metric": "Percentage CPU",
                    "hours": _DEFAULT_METRIC_HOURS,
                },
            ),
            CloudAction(
                name="list_vms",
                risk=ActionRisk.READ,
                description="List Azure Virtual Machines",
                params={"max_results": _MAX_VM_ITEMS},
            ),
            CloudAction(
                name="list_aks_clusters",
                risk=ActionRisk.READ,
                description="List AKS managed clusters",
                params={"max_results": _MAX_AKS_ITEMS},
            ),
            CloudAction(
                name="describe_aks_cluster",
                risk=ActionRisk.READ,
                description="Describe one AKS cluster",
                params={"resource_group": "", "name": ""},
            ),
            CloudAction(
                name="restart_vm",
                risk=ActionRisk.HIGH,
                description="Restart an Azure Virtual Machine (stub only; no live mutate)",
                mutating=True,
                params={"resource_group": "", "vm_name": ""},
            ),
            CloudAction(
                name="scale_app_service",
                risk=ActionRisk.HIGH,
                description="Scale an App Service plan (stub only; no live mutate)",
                mutating=True,
                params={"plan": "", "instances": 1},
            ),
        ]

    def execute(self, action: CloudAction) -> ActionResult:
        # Mutating actions never call the live API in this PR.
        if action.mutating:
            return self._stub_execute(action, force_stub=True)

        mode = self.resolve_mode()
        if mode == "stub":
            return self._stub_execute(action, force_stub=True)

        try:
            return self._live_execute(action)
        except Exception as exc:  # noqa: BLE001 — surface API / client errors to Observer
            return ActionResult(
                ok=False,
                provider=self.provider,
                action=action.name,
                error=f"live azure error: {exc}",
                stub=False,
                evidence={
                    "provider": self.provider,
                    "action": action.name,
                    "stub": False,
                    "mode": "live",
                },
            )

    # ------------------------------------------------------------------ clients

    def _ensure_credential(self) -> Any:
        if self._credential is not None:
            return self._credential
        try:
            from azure.identity import DefaultAzureCredential
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "azure-identity is required for live mode; "
                "install with: pip install 'noops-cloud[azure]' "
                "or set AIOPS_AZURE_MODE=stub"
            ) from exc
        # DefaultAzureCredential picks up AZURE_TENANT_ID / CLIENT_ID / CLIENT_SECRET
        # (or managed identity / Azure CLI) — never log those values.
        self._credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
        return self._credential

    def _ensure_subscription(self) -> str:
        sub = self._effective_subscription()
        if not sub:
            raise RuntimeError(
                "AZURE_SUBSCRIPTION_ID is required for live mode; "
                "or set AIOPS_AZURE_MODE=stub"
            )
        return sub

    def _ensure_monitor(self) -> Any:
        if self._monitor is not None:
            return self._monitor
        try:
            from azure.mgmt.monitor import MonitorManagementClient
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "azure-mgmt-monitor is required for live mode; "
                "install with: pip install 'noops-cloud[azure]' "
                "or set AIOPS_AZURE_MODE=stub"
            ) from exc
        self._monitor = MonitorManagementClient(self._ensure_credential(), self._ensure_subscription())
        return self._monitor

    def _ensure_alerts(self) -> Any:
        if self._alerts is not None:
            return self._alerts
        try:
            from azure.mgmt.alertsmanagement import AlertsManagementClient
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "azure-mgmt-alertsmanagement is required for live mode; "
                "install with: pip install 'noops-cloud[azure]' "
                "or set AIOPS_AZURE_MODE=stub"
            ) from exc
        self._alerts = AlertsManagementClient(self._ensure_credential(), self._ensure_subscription())
        return self._alerts

    def _ensure_compute(self) -> Any:
        if self._compute is not None:
            return self._compute
        try:
            from azure.mgmt.compute import ComputeManagementClient
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "azure-mgmt-compute is required for live mode; "
                "install with: pip install 'noops-cloud[azure]' "
                "or set AIOPS_AZURE_MODE=stub"
            ) from exc
        self._compute = ComputeManagementClient(self._ensure_credential(), self._ensure_subscription())
        return self._compute

    def _ensure_containerservice(self) -> Any:
        if self._containerservice is not None:
            return self._containerservice
        try:
            from azure.mgmt.containerservice import ContainerServiceClient
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "azure-mgmt-containerservice is required for live mode; "
                "install with: pip install 'noops-cloud[azure]' "
                "or set AIOPS_AZURE_MODE=stub"
            ) from exc
        self._containerservice = ContainerServiceClient(
            self._ensure_credential(), self._ensure_subscription()
        )
        return self._containerservice

    # ------------------------------------------------------------------ live

    def _live_execute(self, action: CloudAction) -> ActionResult:
        handlers: dict[str, Callable[[], dict[str, Any]]] = {
            "list_alerts": lambda: self._live_list_alerts(action.params),
            "get_metrics": lambda: self._live_get_metrics(action.params),
            "list_vms": lambda: self._live_list_vms(action.params),
            "list_aks_clusters": lambda: self._live_list_aks_clusters(action.params),
            "describe_aks_cluster": lambda: self._live_describe_aks_cluster(action.params),
        }
        handler = handlers.get(action.name)
        if handler is None:
            return ActionResult(
                ok=False,
                provider=self.provider,
                action=action.name,
                error=f"unknown action: {action.name}",
                stub=False,
            )
        data = handler()
        data["mode"] = "live"
        data.setdefault("subscription_id", self._effective_subscription() or None)
        return ActionResult(
            ok=True,
            provider=self.provider,
            action=action.name,
            data=data,
            stub=False,
            evidence={
                "provider": self.provider,
                "action": action.name,
                "stub": False,
                "mode": "live",
            },
        )

    def _live_list_alerts(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            max_records = int(params.get("max_records", _MAX_ALERT_ITEMS))
        except (TypeError, ValueError):
            max_records = _MAX_ALERT_ITEMS
        max_records = max(1, min(max_records, _MAX_ALERT_ITEMS))

        client = self._ensure_alerts()
        # AlertsManagementClient.alerts.get_all() yields fired / smart detector alerts.
        raw_iter = client.alerts.get_all()
        alerts: list[dict[str, Any]] = []
        for item in raw_iter:
            props = getattr(item, "properties", None)
            essentials = getattr(props, "essentials", None) if props is not None else None
            alerts.append(
                {
                    "name": getattr(essentials, "alert_rule", None)
                    or getattr(item, "name", None),
                    "severity": getattr(essentials, "severity", None),
                    "state": getattr(essentials, "monitor_condition", None)
                    or getattr(essentials, "alert_state", None),
                    "signal_type": getattr(essentials, "signal_type", None),
                    "target_resource": getattr(essentials, "target_resource", None),
                    "monitor_service": getattr(essentials, "monitor_service", None),
                    "id": getattr(item, "id", None),
                }
            )
            if len(alerts) >= max_records:
                break
        return {
            "alerts": alerts,
            "subscription_id": self._effective_subscription() or None,
        }

    def _live_get_metrics(self, params: dict[str, Any]) -> dict[str, Any]:
        resource_id = str(params.get("resource_id") or params.get("resource_uri") or "").strip()
        if not resource_id:
            raise ValueError("get_metrics requires params.resource_id (Azure resource URI)")
        metric = str(params.get("metric") or params.get("metric_name") or "Percentage CPU")
        try:
            hours = int(params.get("hours", _DEFAULT_METRIC_HOURS))
        except (TypeError, ValueError):
            hours = _DEFAULT_METRIC_HOURS
        hours = max(1, min(hours, 24))

        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=hours)
        timespan = f"{start.isoformat().replace('+00:00', 'Z')}/{end.isoformat().replace('+00:00', 'Z')}"

        resp = self._ensure_monitor().metrics.list(
            resource_id,
            timespan=timespan,
            interval="PT5M",
            metricnames=metric,
            aggregation="Average",
        )
        points: list[dict[str, Any]] = []
        for metric_item in getattr(resp, "value", None) or []:
            for ts in getattr(metric_item, "timeseries", None) or []:
                for data in getattr(ts, "data", None) or []:
                    entry: dict[str, Any] = {
                        "timestamp": data.time_stamp.isoformat()
                        if getattr(data, "time_stamp", None)
                        else None,
                    }
                    if getattr(data, "average", None) is not None:
                        entry["average"] = data.average
                    if getattr(data, "total", None) is not None:
                        entry["total"] = data.total
                    if getattr(data, "maximum", None) is not None:
                        entry["maximum"] = data.maximum
                    if getattr(data, "minimum", None) is not None:
                        entry["minimum"] = data.minimum
                    # Skip empty buckets.
                    if len(entry) > 1:
                        points.append(entry)
                    if len(points) >= _MAX_METRIC_POINTS:
                        break
                if len(points) >= _MAX_METRIC_POINTS:
                    break
            if len(points) >= _MAX_METRIC_POINTS:
                break

        latest = points[-1]["average"] if points and "average" in points[-1] else None
        return {
            "metric": metric,
            "resource_id": resource_id,
            "hours": hours,
            "value": latest,
            "datapoints": points,
            "subscription_id": self._effective_subscription() or None,
        }

    def _live_list_vms(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            max_results = int(params.get("max_results", _MAX_VM_ITEMS))
        except (TypeError, ValueError):
            max_results = _MAX_VM_ITEMS
        max_results = max(1, min(max_results, _MAX_VM_ITEMS))

        vms: list[dict[str, Any]] = []
        for vm in self._ensure_compute().virtual_machines.list_all():
            # id looks like /subscriptions/.../resourceGroups/{rg}/providers/.../virtualMachines/{name}
            rg = None
            vid = getattr(vm, "id", None) or ""
            parts = vid.split("/")
            if "resourceGroups" in parts:
                idx = parts.index("resourceGroups")
                if idx + 1 < len(parts):
                    rg = parts[idx + 1]
            vms.append(
                {
                    "name": getattr(vm, "name", None),
                    "resource_group": rg,
                    "location": getattr(vm, "location", None),
                    "vm_size": getattr(getattr(vm, "hardware_profile", None), "vm_size", None),
                    "provisioning_state": getattr(vm, "provisioning_state", None),
                    "id": vid or None,
                }
            )
            if len(vms) >= max_results:
                break
        return {
            "vms": vms,
            "subscription_id": self._effective_subscription() or None,
        }

    def _live_list_aks_clusters(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            max_results = int(params.get("max_results", _MAX_AKS_ITEMS))
        except (TypeError, ValueError):
            max_results = _MAX_AKS_ITEMS
        max_results = max(1, min(max_results, _MAX_AKS_ITEMS))

        clusters: list[dict[str, Any]] = []
        for cluster in self._ensure_containerservice().managed_clusters.list():
            clusters.append(
                {
                    "name": getattr(cluster, "name", None),
                    "location": getattr(cluster, "location", None),
                    "kubernetes_version": getattr(cluster, "kubernetes_version", None),
                    "provisioning_state": getattr(cluster, "provisioning_state", None),
                    "power_state": getattr(
                        getattr(cluster, "power_state", None), "code", None
                    ),
                    "fqdn": getattr(cluster, "fqdn", None),
                    "id": getattr(cluster, "id", None),
                }
            )
            if len(clusters) >= max_results:
                break
        return {
            "clusters": clusters,
            "subscription_id": self._effective_subscription() or None,
        }

    def _live_describe_aks_cluster(self, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or params.get("cluster") or "").strip()
        resource_group = str(params.get("resource_group") or params.get("rg") or "").strip()
        if not name or not resource_group:
            raise ValueError("describe_aks_cluster requires params.resource_group and params.name")
        cluster = self._ensure_containerservice().managed_clusters.get(resource_group, name)
        return {
            "name": getattr(cluster, "name", name),
            "resource_group": resource_group,
            "location": getattr(cluster, "location", None),
            "kubernetes_version": getattr(cluster, "kubernetes_version", None),
            "provisioning_state": getattr(cluster, "provisioning_state", None),
            "power_state": getattr(getattr(cluster, "power_state", None), "code", None),
            "fqdn": getattr(cluster, "fqdn", None),
            "node_resource_group": getattr(cluster, "node_resource_group", None),
            "id": getattr(cluster, "id", None),
            "subscription_id": self._effective_subscription() or None,
        }

    # ------------------------------------------------------------------ stub

    def _stub_execute(self, action: CloudAction, *, force_stub: bool) -> ActionResult:
        stub = True if force_stub else not self.available()
        data: dict[str, Any]
        if action.name == "list_alerts":
            data = {
                "alerts": [
                    {"name": "disk-pressure", "severity": "Sev2", "state": "Fired"},
                ],
                "mode": "stub",
            }
        elif action.name == "get_metrics":
            data = {
                "metric": action.params.get("metric", "Percentage CPU"),
                "resource_id": action.params.get("resource_id") or "",
                "value": 72.5,
                "datapoints": [{"average": 72.5}],
                "mode": "stub",
            }
        elif action.name == "list_vms":
            data = {
                "vms": [
                    {
                        "name": "app-vm",
                        "resource_group": "rg",
                        "location": "eastus",
                        "vm_size": "Standard_D2s_v3",
                        "provisioning_state": "Succeeded",
                        "id": "/subscriptions/stub/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/app-vm",
                    }
                ],
                "mode": "stub",
            }
        elif action.name == "list_aks_clusters":
            data = {
                "clusters": [
                    {
                        "name": "demo-aks",
                        "location": "eastus",
                        "kubernetes_version": "1.29.0",
                        "provisioning_state": "Succeeded",
                        "power_state": "Running",
                        "fqdn": "demo-aks.eastus.azmk8s.local",
                        "id": "/subscriptions/stub/resourceGroups/rg/providers/Microsoft.ContainerService/managedClusters/demo-aks",
                    }
                ],
                "mode": "stub",
            }
        elif action.name == "describe_aks_cluster":
            name = action.params.get("name") or "demo-aks"
            rg = action.params.get("resource_group") or "rg"
            data = {
                "name": name,
                "resource_group": rg,
                "location": "eastus",
                "kubernetes_version": "1.29.0",
                "provisioning_state": "Succeeded",
                "power_state": "Running",
                "fqdn": f"{name}.eastus.azmk8s.local",
                "node_resource_group": f"MC_{rg}_{name}_eastus",
                "id": f"/subscriptions/stub/resourceGroups/{rg}/providers/Microsoft.ContainerService/managedClusters/{name}",
                "mode": "stub",
            }
        elif action.name == "restart_vm":
            data = {
                "vm": action.params.get("vm_name", "app-vm"),
                "status": "Restarting",
                "mode": "stub",
            }
        elif action.name == "scale_app_service":
            data = {
                "plan": action.params.get("plan", "prod-plan"),
                "instances": action.params.get("instances", 1),
                "status": "Scaling",
                "mode": "stub",
            }
        else:
            return ActionResult(
                ok=False,
                provider=self.provider,
                action=action.name,
                error=f"unknown action: {action.name}",
                stub=stub,
            )
        return ActionResult(
            ok=True,
            provider=self.provider,
            action=action.name,
            data=data,
            stub=stub,
            evidence={
                "provider": self.provider,
                "action": action.name,
                "stub": stub,
                "mode": "stub",
            },
        )
