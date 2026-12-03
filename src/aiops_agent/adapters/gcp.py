"""GCP provider adapter — live reads when credentials / project exist.

Write / mutate actions stay deterministic stubs in this release (HITL path only).
Force stub with ``AIOPS_GCP_MODE=stub`` so CI / ``--eval`` / ``--shadow`` stay offline.
Never log secret values.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator

from aiops_agent.adapters.base import ActionResult, ActionRisk, CloudAction, CloudAdapter

_MAX_INCIDENT_ITEMS = 50
_MAX_INSTANCE_ITEMS = 100
_MAX_GKE_ITEMS = 50
_DEFAULT_METRIC_HOURS = 1
_MAX_TIMESERIES_POINTS = 50
_DEFAULT_METRIC = "compute.googleapis.com/instance/cpu/utilization"


def _env_mode() -> str | None:
    raw = os.environ.get("AIOPS_GCP_MODE", "").strip().lower()
    if raw in ("live", "stub"):
        return raw
    return None


def _project_id() -> str:
    return (
        os.environ.get("GCP_PROJECT")
        or os.environ.get("GCLOUD_PROJECT")
        or os.environ.get("GOOGLE_CLOUD_PROJECT")
        or ""
    ).strip()


def _gcp_sdk_importable() -> bool:
    try:
        from google.cloud import monitoring_v3  # noqa: F401
    except ImportError:
        return False
    return True


@contextmanager
def force_gcp_stub_mode() -> Iterator[None]:
    """Temporarily force ``AIOPS_GCP_MODE=stub`` (used by eval / shadow)."""
    previous = os.environ.get("AIOPS_GCP_MODE")
    os.environ["AIOPS_GCP_MODE"] = "stub"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("AIOPS_GCP_MODE", None)
        else:
            os.environ["AIOPS_GCP_MODE"] = previous


class GCPAdapter(CloudAdapter):
    provider = "gcp"

    def __init__(
        self,
        *,
        monitoring: Any | None = None,
        alert_policies: Any | None = None,
        compute: Any | None = None,
        container: Any | None = None,
        project: str | None = None,
    ) -> None:
        """Optional clients enable unit tests without real GCP calls."""
        self._monitoring = monitoring
        self._alert_policies = alert_policies
        self._compute = compute
        self._container = container
        self._project_override = project

    def available(self) -> bool:
        """True when ADC path or project env vars exist.

        Does not log or return secret values — only presence checks.
        """
        return bool(
            os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
            or os.environ.get("GCLOUD_PROJECT")
            or os.environ.get("GCP_PROJECT")
            or os.environ.get("GOOGLE_CLOUD_PROJECT")
        )

    def resolve_mode(self) -> str:
        """Return ``live`` or ``stub``.

        - ``AIOPS_GCP_MODE=stub`` → always stub
        - ``AIOPS_GCP_MODE=live`` → live when credentials (or injected clients) exist
        - unset (auto) → live when credentials exist **and** GCP SDK is importable
          (or clients were injected); otherwise stub
        """
        forced = _env_mode()
        if forced == "stub":
            return "stub"
        if self._has_injected_clients():
            return "live"
        if forced == "live":
            return "live" if self.available() else "stub"
        if self.available() and _gcp_sdk_importable():
            return "live"
        return "stub"

    def _has_injected_clients(self) -> bool:
        return any(
            x is not None
            for x in (self._monitoring, self._alert_policies, self._compute, self._container)
        )

    def _effective_project(self) -> str:
        return (self._project_override or _project_id() or "").strip()

    def list_actions(self) -> list[CloudAction]:
        return [
            CloudAction(
                name="list_incidents",
                risk=ActionRisk.READ,
                description="List Cloud Monitoring alert policies (incident proxies)",
                params={"max_records": _MAX_INCIDENT_ITEMS},
            ),
            CloudAction(
                name="query_timeseries",
                risk=ActionRisk.READ,
                description="Query Cloud Monitoring time series (bounded)",
                params={
                    "metric": _DEFAULT_METRIC,
                    "hours": _DEFAULT_METRIC_HOURS,
                },
            ),
            CloudAction(
                name="list_instances",
                risk=ActionRisk.READ,
                description="List Compute Engine instances",
                params={"max_results": _MAX_INSTANCE_ITEMS},
            ),
            CloudAction(
                name="list_gke_clusters",
                risk=ActionRisk.READ,
                description="List GKE clusters",
                params={"max_results": _MAX_GKE_ITEMS},
            ),
            CloudAction(
                name="describe_gke_cluster",
                risk=ActionRisk.READ,
                description="Describe one GKE cluster",
                params={"location": "", "name": ""},
            ),
            CloudAction(
                name="restart_gke_deployment",
                risk=ActionRisk.HIGH,
                description="Rollout restart a GKE Deployment (stub only; no live mutate)",
                mutating=True,
                params={"namespace": "default", "deployment": ""},
            ),
            CloudAction(
                name="resize_mig",
                risk=ActionRisk.HIGH,
                description="Resize a Managed Instance Group (stub only; no live mutate)",
                mutating=True,
                params={"mig": "", "size": 1},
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
                error=f"live gcp error: {exc}",
                stub=False,
                evidence={
                    "provider": self.provider,
                    "action": action.name,
                    "stub": False,
                    "mode": "live",
                },
            )

    # ------------------------------------------------------------------ clients

    def _ensure_project(self) -> str:
        project = self._effective_project()
        if not project:
            raise RuntimeError(
                "GCP_PROJECT / GCLOUD_PROJECT / GOOGLE_CLOUD_PROJECT is required for live mode; "
                "or set AIOPS_GCP_MODE=stub"
            )
        return project

    def _ensure_alert_policies(self) -> Any:
        if self._alert_policies is not None:
            return self._alert_policies
        try:
            from google.cloud import monitoring_v3
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "google-cloud-monitoring is required for live mode; "
                "install with: pip install 'noops-cloud[gcp]' "
                "or set AIOPS_GCP_MODE=stub"
            ) from exc
        self._alert_policies = monitoring_v3.AlertPolicyServiceClient()
        return self._alert_policies

    def _ensure_monitoring(self) -> Any:
        if self._monitoring is not None:
            return self._monitoring
        try:
            from google.cloud import monitoring_v3
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "google-cloud-monitoring is required for live mode; "
                "install with: pip install 'noops-cloud[gcp]' "
                "or set AIOPS_GCP_MODE=stub"
            ) from exc
        self._monitoring = monitoring_v3.MetricServiceClient()
        return self._monitoring

    def _ensure_compute(self) -> Any:
        if self._compute is not None:
            return self._compute
        try:
            from google.cloud import compute_v1
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "google-cloud-compute is required for live mode; "
                "install with: pip install 'noops-cloud[gcp]' "
                "or set AIOPS_GCP_MODE=stub"
            ) from exc
        self._compute = compute_v1.InstancesClient()
        return self._compute

    def _ensure_container(self) -> Any:
        if self._container is not None:
            return self._container
        try:
            from google.cloud import container_v1
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "google-cloud-container is required for live mode; "
                "install with: pip install 'noops-cloud[gcp]' "
                "or set AIOPS_GCP_MODE=stub"
            ) from exc
        self._container = container_v1.ClusterManagerClient()
        return self._container

    # ------------------------------------------------------------------ live

    def _live_execute(self, action: CloudAction) -> ActionResult:
        handlers: dict[str, Callable[[], dict[str, Any]]] = {
            "list_incidents": lambda: self._live_list_incidents(action.params),
            "query_timeseries": lambda: self._live_query_timeseries(action.params),
            "list_instances": lambda: self._live_list_instances(action.params),
            "list_gke_clusters": lambda: self._live_list_gke_clusters(action.params),
            "describe_gke_cluster": lambda: self._live_describe_gke_cluster(action.params),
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
        data.setdefault("project", self._effective_project() or None)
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

    def _live_list_incidents(self, params: dict[str, Any]) -> dict[str, Any]:
        """List Cloud Monitoring alert policies as incident proxies.

        Full Incident Management API is product-specific; alert policies are the
        portable read surface for ops triage in this release.
        """
        try:
            max_records = int(params.get("max_records", _MAX_INCIDENT_ITEMS))
        except (TypeError, ValueError):
            max_records = _MAX_INCIDENT_ITEMS
        max_records = max(1, min(max_records, _MAX_INCIDENT_ITEMS))

        project = self._ensure_project()
        client = self._ensure_alert_policies()
        # Prefer request= kw when available; mocks may accept name= only.
        try:
            policies_iter = client.list_alert_policies(request={"name": f"projects/{project}"})
        except TypeError:
            policies_iter = client.list_alert_policies(name=f"projects/{project}")

        incidents: list[dict[str, Any]] = []
        for policy in policies_iter:
            enabled = getattr(policy, "enabled", None)
            if hasattr(enabled, "value"):
                enabled = enabled.value
            state = "open" if enabled else "disabled"
            documentation = getattr(policy, "documentation", None)
            severity = None
            if documentation is not None:
                severity = getattr(documentation, "subject", None) or getattr(
                    documentation, "content", None
                )
            incidents.append(
                {
                    "policy": getattr(policy, "display_name", None)
                    or getattr(policy, "name", None),
                    "state": state,
                    "severity": severity or "P2",
                    "name": getattr(policy, "name", None),
                    "enabled": bool(enabled),
                }
            )
            if len(incidents) >= max_records:
                break
        return {"incidents": incidents, "project": project}

    def _live_query_timeseries(self, params: dict[str, Any]) -> dict[str, Any]:
        project = self._ensure_project()
        metric = str(params.get("metric") or params.get("metric_type") or _DEFAULT_METRIC)
        try:
            hours = int(params.get("hours", _DEFAULT_METRIC_HOURS))
        except (TypeError, ValueError):
            hours = _DEFAULT_METRIC_HOURS
        hours = max(1, min(hours, 24))

        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=hours)
        client = self._ensure_monitoring()
        filter_str = str(params.get("filter") or f'metric.type = "{metric}"')

        # Prefer typed request when google-cloud-monitoring is installed; mocks /
        # injected clients can accept the simpler keyword form.
        series_iter: Any
        try:
            from google.cloud import monitoring_v3
            from google.protobuf.timestamp_pb2 import Timestamp

            interval = monitoring_v3.TimeInterval()
            end_ts = Timestamp()
            end_ts.FromDatetime(end)
            start_ts = Timestamp()
            start_ts.FromDatetime(start)
            interval.end_time = end_ts
            interval.start_time = start_ts
            request: dict[str, Any] = {
                "name": f"projects/{project}",
                "filter": filter_str,
                "interval": interval,
                "view": monitoring_v3.ListTimeSeriesRequest.TimeSeriesView.FULL,
            }
            try:
                series_iter = client.list_time_series(request=request)
            except TypeError:
                series_iter = client.list_time_series(**request)
        except ImportError:
            series_iter = client.list_time_series(
                name=f"projects/{project}",
                filter=filter_str,
                start_time=start.isoformat(),
                end_time=end.isoformat(),
            )

        points: list[dict[str, Any]] = []
        series_count = 0
        for series in series_iter:
            series_count += 1
            resource_type = getattr(getattr(series, "resource", None), "type", None)
            for point in getattr(series, "points", None) or []:
                value = getattr(point, "value", None)
                numeric = None
                if value is not None:
                    if getattr(value, "double_value", None) is not None:
                        numeric = value.double_value
                    elif getattr(value, "int64_value", None) is not None:
                        numeric = value.int64_value
                interval_obj = getattr(point, "interval", None)
                end_time = getattr(interval_obj, "end_time", None) if interval_obj else None
                ts = None
                if end_time is not None:
                    try:
                        ts = end_time.rfc3339() if hasattr(end_time, "rfc3339") else str(end_time)
                    except Exception:  # noqa: BLE001
                        ts = str(end_time)
                points.append(
                    {
                        "value": numeric,
                        "timestamp": ts,
                        "resource_type": resource_type,
                    }
                )
                if len(points) >= _MAX_TIMESERIES_POINTS:
                    break
            if len(points) >= _MAX_TIMESERIES_POINTS:
                break

        return {
            "metric": metric,
            "hours": hours,
            "points": points,
            "series_count": series_count,
            "project": project,
        }

    def _live_list_instances(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            max_results = int(params.get("max_results", _MAX_INSTANCE_ITEMS))
        except (TypeError, ValueError):
            max_results = _MAX_INSTANCE_ITEMS
        max_results = max(1, min(max_results, _MAX_INSTANCE_ITEMS))

        project = self._ensure_project()
        client = self._ensure_compute()
        # aggregated_list returns (zone, response) pairs across all zones.
        try:
            pages = client.aggregated_list(project=project)
        except TypeError:
            pages = client.aggregated_list(request={"project": project})

        instances: list[dict[str, Any]] = []
        for zone_key, response in pages:
            scoped = getattr(response, "instances", None) or []
            for inst in scoped:
                zone = zone_key
                if isinstance(zone_key, str) and zone_key.startswith("zones/"):
                    zone = zone_key.split("/", 1)[1]
                instances.append(
                    {
                        "name": getattr(inst, "name", None),
                        "zone": zone,
                        "status": getattr(inst, "status", None),
                        "machine_type": (getattr(inst, "machine_type", None) or "").rsplit("/", 1)[
                            -1
                        ]
                        or None,
                        "id": str(getattr(inst, "id", "") or "") or None,
                    }
                )
                if len(instances) >= max_results:
                    return {"instances": instances, "project": project}
        return {"instances": instances, "project": project}

    def _live_list_gke_clusters(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            max_results = int(params.get("max_results", _MAX_GKE_ITEMS))
        except (TypeError, ValueError):
            max_results = _MAX_GKE_ITEMS
        max_results = max(1, min(max_results, _MAX_GKE_ITEMS))

        project = self._ensure_project()
        parent = f"projects/{project}/locations/-"
        client = self._ensure_container()
        try:
            resp = client.list_clusters(parent=parent)
        except TypeError:
            resp = client.list_clusters(request={"parent": parent})

        clusters_raw = getattr(resp, "clusters", None) or resp or []
        clusters: list[dict[str, Any]] = []
        for cluster in clusters_raw:
            clusters.append(
                {
                    "name": getattr(cluster, "name", None),
                    "location": getattr(cluster, "location", None),
                    "status": getattr(cluster, "status", None),
                    "current_master_version": getattr(cluster, "current_master_version", None),
                    "endpoint": getattr(cluster, "endpoint", None),
                }
            )
            if len(clusters) >= max_results:
                break
        return {"clusters": clusters, "project": project}

    def _live_describe_gke_cluster(self, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or params.get("cluster") or "").strip()
        location = str(params.get("location") or params.get("zone") or params.get("region") or "").strip()
        if not name or not location:
            raise ValueError("describe_gke_cluster requires params.location and params.name")
        project = self._ensure_project()
        cluster_name = f"projects/{project}/locations/{location}/clusters/{name}"
        client = self._ensure_container()
        try:
            cluster = client.get_cluster(name=cluster_name)
        except TypeError:
            cluster = client.get_cluster(request={"name": cluster_name})
        return {
            "name": getattr(cluster, "name", name),
            "location": getattr(cluster, "location", location),
            "status": getattr(cluster, "status", None),
            "current_master_version": getattr(cluster, "current_master_version", None),
            "endpoint": getattr(cluster, "endpoint", None),
            "network": getattr(cluster, "network", None),
            "project": project,
        }

    # ------------------------------------------------------------------ stub

    def _stub_execute(self, action: CloudAction, *, force_stub: bool) -> ActionResult:
        stub = True if force_stub else not self.available()
        data: dict[str, Any]
        if action.name == "list_incidents":
            data = {
                "incidents": [
                    {"policy": "latency-slo", "state": "open", "severity": "P2"},
                ],
                "mode": "stub",
            }
        elif action.name == "query_timeseries":
            data = {
                "metric": action.params.get("metric", _DEFAULT_METRIC),
                "points": [{"value": 0.91}],
                "mode": "stub",
            }
        elif action.name == "list_instances":
            data = {
                "instances": [
                    {
                        "name": "api-stub",
                        "zone": "us-central1-a",
                        "status": "RUNNING",
                        "machine_type": "e2-medium",
                        "id": "1234567890",
                    }
                ],
                "project": self._effective_project() or "stub-project",
                "mode": "stub",
            }
        elif action.name == "list_gke_clusters":
            data = {
                "clusters": [
                    {
                        "name": "demo-gke",
                        "location": "us-central1",
                        "status": "RUNNING",
                        "current_master_version": "1.29.0-gke.1",
                        "endpoint": "10.0.0.1",
                    }
                ],
                "project": self._effective_project() or "stub-project",
                "mode": "stub",
            }
        elif action.name == "describe_gke_cluster":
            name = action.params.get("name") or "demo-gke"
            location = action.params.get("location") or "us-central1"
            data = {
                "name": name,
                "location": location,
                "status": "RUNNING",
                "current_master_version": "1.29.0-gke.1",
                "endpoint": "10.0.0.1",
                "network": "default",
                "project": self._effective_project() or "stub-project",
                "mode": "stub",
            }
        elif action.name == "restart_gke_deployment":
            data = {
                "deployment": action.params.get("deployment", "api"),
                "namespace": action.params.get("namespace", "default"),
                "status": "rollout-restarted",
                "mode": "stub",
            }
        elif action.name == "resize_mig":
            data = {
                "mig": action.params.get("mig", "web-mig"),
                "size": action.params.get("size", 1),
                "status": "resizing",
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
