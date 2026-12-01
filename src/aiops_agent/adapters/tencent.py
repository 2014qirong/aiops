"""Tencent Cloud (腾讯云 / qcloud) adapter — live reads when SecretId/Key present.

Read-only APIs only in this release (CVM / TKE / Monitor / regions).
Force stub with ``AIOPS_TENCENT_MODE=stub`` so CI / ``--eval`` / ``--shadow`` stay offline.
Never log secret values.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, Iterator

from aiops_agent.adapters.base import ActionResult, ActionRisk, CloudAction, CloudAdapter

_DEFAULT_REGION = "ap-guangzhou"


def _env_mode() -> str | None:
    raw = os.environ.get("AIOPS_TENCENT_MODE", "").strip().lower()
    if raw in ("live", "stub"):
        return raw
    return None


def _secret_id() -> str:
    return (os.environ.get("TENCENTCLOUD_SECRET_ID") or "").strip()


def _secret_key() -> str:
    return (os.environ.get("TENCENTCLOUD_SECRET_KEY") or "").strip()


def _region() -> str:
    return (os.environ.get("TENCENTCLOUD_REGION") or _DEFAULT_REGION).strip() or _DEFAULT_REGION


def _tencent_sdk_importable() -> bool:
    try:
        from tencentcloud.common import credential  # noqa: F401
    except ImportError:
        return False
    return True


@contextmanager
def force_tencent_stub_mode() -> Iterator[None]:
    """Temporarily force ``AIOPS_TENCENT_MODE=stub`` (used by eval / shadow)."""
    previous = os.environ.get("AIOPS_TENCENT_MODE")
    os.environ["AIOPS_TENCENT_MODE"] = "stub"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("AIOPS_TENCENT_MODE", None)
        else:
            os.environ["AIOPS_TENCENT_MODE"] = previous


def _obj_to_dict(obj: Any) -> Any:
    """Best-effort convert Tencent SDK model / nested objects to plain data."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _obj_to_dict(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_obj_to_dict(x) for x in obj]
    if hasattr(obj, "_serialize"):
        try:
            return _obj_to_dict(obj._serialize())  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
    if hasattr(obj, "__dict__"):
        return {
            k: _obj_to_dict(v)
            for k, v in vars(obj).items()
            if not k.startswith("_") and not callable(v)
        }
    return str(obj)


class TencentAdapter(CloudAdapter):
    """Provider id: ``tencent`` (alias ``qcloud`` in registry)."""

    provider = "tencent"

    def __init__(
        self,
        *,
        cvm: Any | None = None,
        tke: Any | None = None,
        monitor: Any | None = None,
        region: str | None = None,
    ) -> None:
        """Optional clients enable unit tests without real credentials / SDK."""
        self._cvm = cvm
        self._tke = tke
        self._monitor = monitor
        self._region_override = region

    def available(self) -> bool:
        """True when SecretId and SecretKey environment variables are set."""
        return bool(_secret_id() and _secret_key())

    def resolve_mode(self) -> str:
        """Return ``live`` or ``stub``.

        - ``AIOPS_TENCENT_MODE=stub`` → always stub
        - ``AIOPS_TENCENT_MODE=live`` → live when credentials (or injected clients) exist
        - unset (auto) → live when credentials exist **and** SDK is importable
          (or clients were injected); otherwise stub
        """
        forced = _env_mode()
        if forced == "stub":
            return "stub"
        if self._has_injected_clients():
            return "live"
        if forced == "live":
            return "live" if self.available() else "stub"
        if self.available() and _tencent_sdk_importable():
            return "live"
        return "stub"

    def _has_injected_clients(self) -> bool:
        return self._cvm is not None or self._tke is not None or self._monitor is not None

    def _effective_region(self, params: dict[str, Any] | None = None) -> str:
        if params and params.get("region"):
            return str(params["region"])
        if self._region_override:
            return self._region_override
        return _region()

    def list_actions(self) -> list[CloudAction]:
        region = self._effective_region()
        return [
            CloudAction(
                name="describe_instances",
                risk=ActionRisk.READ,
                description="List CVM instances (DescribeInstances)",
                params={"region": region, "limit": 20},
            ),
            CloudAction(
                name="describe_instance",
                risk=ActionRisk.READ,
                description="Describe one CVM instance by InstanceId",
                params={"region": region, "instance_id": ""},
            ),
            CloudAction(
                name="list_clusters",
                risk=ActionRisk.READ,
                description="List TKE clusters (DescribeClusters)",
                params={"region": region, "limit": 20},
            ),
            CloudAction(
                name="describe_cluster",
                risk=ActionRisk.READ,
                description="Describe one TKE cluster by ClusterId",
                params={"region": region, "cluster_id": ""},
            ),
            CloudAction(
                name="get_monitor_data",
                risk=ActionRisk.READ,
                description="Fetch Cloud Monitor metric datapoints (GetMonitorData)",
                params={
                    "region": region,
                    "namespace": "QCE/CVM",
                    "metric": "CPUUsage",
                    "period": 60,
                },
            ),
            CloudAction(
                name="describe_alarms",
                risk=ActionRisk.READ,
                description="List Cloud Monitor alarm histories (DescribeAlarmHistories)",
                params={"region": region, "limit": 20},
            ),
            CloudAction(
                name="list_regions",
                risk=ActionRisk.READ,
                description="List CVM regions (DescribeRegions)",
                params={},
            ),
            CloudAction(
                name="list_zones",
                risk=ActionRisk.READ,
                description="List availability zones in a region (DescribeZones)",
                params={"region": region},
            ),
        ]

    def execute(self, action: CloudAction) -> ActionResult:
        # This adapter is read-only; refuse mutating flags defensively.
        if action.mutating:
            return ActionResult(
                ok=False,
                provider=self.provider,
                action=action.name,
                error="tencent adapter is read-only; mutating actions are not supported",
                stub=True,
                evidence={
                    "provider": self.provider,
                    "action": action.name,
                    "stub": True,
                    "mode": "stub",
                },
            )

        mode = self.resolve_mode()
        if mode == "stub":
            return self._stub_execute(action)

        try:
            return self._live_execute(action)
        except Exception as exc:  # noqa: BLE001 — surface API / client errors to Observer
            return ActionResult(
                ok=False,
                provider=self.provider,
                action=action.name,
                error=f"live tencent error: {exc}",
                stub=False,
                evidence={
                    "provider": self.provider,
                    "action": action.name,
                    "stub": False,
                    "mode": "live",
                },
            )

    # ------------------------------------------------------------------ clients

    def _credential(self) -> Any:
        from tencentcloud.common import credential

        sid, skey = _secret_id(), _secret_key()
        if not sid or not skey:
            raise RuntimeError(
                "TENCENTCLOUD_SECRET_ID and TENCENTCLOUD_SECRET_KEY are required for live mode; "
                "or set AIOPS_TENCENT_MODE=stub"
            )
        return credential.Credential(sid, skey)

    def _client_profile(self, service: str, region: str) -> Any:
        from tencentcloud.common.profile.client_profile import ClientProfile
        from tencentcloud.common.profile.http_profile import HttpProfile

        http = HttpProfile()
        http.endpoint = f"{service}.tencentcloudapi.com"
        profile = ClientProfile()
        profile.httpProfile = http
        return profile

    def _ensure_cvm(self, region: str) -> Any:
        if self._cvm is not None:
            return self._cvm
        try:
            from tencentcloud.cvm.v20170312 import cvm_client
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "tencentcloud CVM SDK is required for live mode; "
                "install with: pip install 'noops-cloud[tencent]' "
                "or set AIOPS_TENCENT_MODE=stub"
            ) from exc
        client = cvm_client.CvmClient(self._credential(), region, self._client_profile("cvm", region))
        self._cvm = client
        return client

    def _ensure_tke(self, region: str) -> Any:
        if self._tke is not None:
            return self._tke
        try:
            from tencentcloud.tke.v20180525 import tke_client
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "tencentcloud TKE SDK is required for live mode; "
                "install with: pip install 'noops-cloud[tencent]' "
                "or set AIOPS_TENCENT_MODE=stub"
            ) from exc
        client = tke_client.TkeClient(self._credential(), region, self._client_profile("tke", region))
        self._tke = client
        return client

    def _ensure_monitor(self, region: str) -> Any:
        if self._monitor is not None:
            return self._monitor
        try:
            from tencentcloud.monitor.v20180724 import monitor_client
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "tencentcloud Monitor SDK is required for live mode; "
                "install with: pip install 'noops-cloud[tencent]' "
                "or set AIOPS_TENCENT_MODE=stub"
            ) from exc
        client = monitor_client.MonitorClient(
            self._credential(), region, self._client_profile("monitor", region)
        )
        self._monitor = client
        return client

    # ------------------------------------------------------------------ live

    def _cvm_request(self, name: str) -> Any:
        try:
            from tencentcloud.cvm.v20170312 import models
        except ImportError:
            return SimpleNamespace()
        return getattr(models, name)()

    def _tke_request(self, name: str) -> Any:
        try:
            from tencentcloud.tke.v20180525 import models
        except ImportError:
            return SimpleNamespace()
        return getattr(models, name)()

    def _monitor_request(self, name: str) -> Any:
        try:
            from tencentcloud.monitor.v20180724 import models
        except ImportError:
            return SimpleNamespace()
        return getattr(models, name)()

    def _live_execute(self, action: CloudAction) -> ActionResult:
        handlers = {
            "describe_instances": lambda: self._live_describe_instances(action.params),
            "describe_instance": lambda: self._live_describe_instance(action.params),
            "list_clusters": lambda: self._live_list_clusters(action.params),
            "describe_cluster": lambda: self._live_describe_cluster(action.params),
            "get_monitor_data": lambda: self._live_get_monitor_data(action.params),
            "describe_alarms": lambda: self._live_describe_alarms(action.params),
            "list_regions": self._live_list_regions,
            "list_zones": lambda: self._live_list_zones(action.params),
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

    def _live_describe_instances(self, params: dict[str, Any]) -> dict[str, Any]:
        region = self._effective_region(params)
        req = self._cvm_request("DescribeInstancesRequest")
        limit = int(params.get("limit", 20) or 20)
        req.Limit = max(1, min(limit, 100))
        offset = params.get("offset")
        if offset is not None:
            req.Offset = int(offset)
        instance_ids = params.get("instance_ids") or []
        if params.get("instance_id"):
            instance_ids = list(instance_ids) + [params["instance_id"]]
        if instance_ids:
            req.InstanceIds = [str(x) for x in instance_ids]
        resp = self._ensure_cvm(region).DescribeInstances(req)
        items = getattr(resp, "InstanceSet", None) or []
        instances = []
        for inst in items:
            instances.append(
                {
                    "instance_id": getattr(inst, "InstanceId", None),
                    "instance_name": getattr(inst, "InstanceName", None),
                    "instance_state": getattr(inst, "InstanceState", None),
                    "instance_type": getattr(inst, "InstanceType", None),
                    "zone": getattr(inst, "Placement", None)
                    and getattr(inst.Placement, "Zone", None),
                    "private_ip_addresses": list(getattr(inst, "PrivateIpAddresses", None) or []),
                    "public_ip_addresses": list(getattr(inst, "PublicIpAddresses", None) or []),
                    "cpu": getattr(inst, "CPU", None),
                    "memory": getattr(inst, "Memory", None),
                }
            )
        return {
            "region": region,
            "total": getattr(resp, "TotalCount", len(instances)),
            "instances": instances,
        }

    def _live_describe_instance(self, params: dict[str, Any]) -> dict[str, Any]:
        instance_id = str(params.get("instance_id") or params.get("InstanceId") or "")
        if not instance_id:
            raise ValueError("describe_instance requires params.instance_id")
        data = self._live_describe_instances({**params, "instance_ids": [instance_id], "limit": 1})
        instances = data.get("instances") or []
        if not instances:
            raise RuntimeError(f"instance not found: {instance_id}")
        return {
            "region": data["region"],
            "instance": instances[0],
        }

    def _live_list_clusters(self, params: dict[str, Any]) -> dict[str, Any]:
        region = self._effective_region(params)
        req = self._tke_request("DescribeClustersRequest")
        limit = int(params.get("limit", 20) or 20)
        req.Limit = max(1, min(limit, 100))
        offset = params.get("offset")
        if offset is not None:
            req.Offset = int(offset)
        cluster_ids = params.get("cluster_ids") or []
        if params.get("cluster_id"):
            cluster_ids = list(cluster_ids) + [params["cluster_id"]]
        if cluster_ids:
            req.ClusterIds = [str(x) for x in cluster_ids]
        resp = self._ensure_tke(region).DescribeClusters(req)
        items = getattr(resp, "Clusters", None) or []
        clusters = []
        for c in items:
            clusters.append(
                {
                    "cluster_id": getattr(c, "ClusterId", None),
                    "cluster_name": getattr(c, "ClusterName", None),
                    "cluster_type": getattr(c, "ClusterType", None),
                    "cluster_status": getattr(c, "ClusterStatus", None),
                    "cluster_version": getattr(c, "ClusterVersion", None),
                    "cluster_os": getattr(c, "ClusterOs", None),
                    "cluster_description": getattr(c, "ClusterDescription", None),
                }
            )
        return {
            "region": region,
            "total": getattr(resp, "TotalCount", len(clusters)),
            "clusters": clusters,
        }

    def _live_describe_cluster(self, params: dict[str, Any]) -> dict[str, Any]:
        cluster_id = str(params.get("cluster_id") or params.get("ClusterId") or "")
        if not cluster_id:
            raise ValueError("describe_cluster requires params.cluster_id")
        data = self._live_list_clusters({**params, "cluster_ids": [cluster_id], "limit": 1})
        clusters = data.get("clusters") or []
        if not clusters:
            raise RuntimeError(f"cluster not found: {cluster_id}")
        return {
            "region": data["region"],
            "cluster": clusters[0],
        }

    def _live_get_monitor_data(self, params: dict[str, Any]) -> dict[str, Any]:
        region = self._effective_region(params)
        namespace = str(params.get("namespace") or "QCE/CVM")
        metric = str(params.get("metric") or params.get("metric_name") or "CPUUsage")
        period = int(params.get("period") or 60)
        req = self._monitor_request("GetMonitorDataRequest")
        req.Namespace = namespace
        req.MetricName = metric
        req.Period = period
        # Optional time window / instances when caller provides them.
        if params.get("start_time"):
            req.StartTime = str(params["start_time"])
        if params.get("end_time"):
            req.EndTime = str(params["end_time"])
        instances = params.get("instances")
        if instances:
            req.Instances = _obj_to_dict(instances)
        resp = self._ensure_monitor(region).GetMonitorData(req)
        points = getattr(resp, "DataPoints", None) or []
        datapoints = []
        for p in points:
            datapoints.append(
                {
                    "dimensions": _obj_to_dict(getattr(p, "Dimensions", None)),
                    "timestamps": list(getattr(p, "Timestamps", None) or []),
                    "values": list(getattr(p, "Values", None) or []),
                }
            )
        return {
            "region": region,
            "namespace": namespace,
            "metric": metric,
            "period": period,
            "start_time": getattr(resp, "StartTime", None),
            "end_time": getattr(resp, "EndTime", None),
            "datapoints": datapoints,
        }

    def _live_describe_alarms(self, params: dict[str, Any]) -> dict[str, Any]:
        region = self._effective_region(params)
        req = self._monitor_request("DescribeAlarmHistoriesRequest")
        # Module is required by the API; "monitor" is the standard product module.
        req.Module = str(params.get("module") or "monitor")
        limit = int(params.get("limit", 20) or 20)
        req.PageSize = max(1, min(limit, 100))
        page = params.get("page") or params.get("page_number")
        if page is not None:
            req.PageNumber = int(page)
        if params.get("start_time"):
            # API expects unix seconds for StartTime / EndTime on histories.
            req.StartTime = int(params["start_time"])
        if params.get("end_time"):
            req.EndTime = int(params["end_time"])
        resp = self._ensure_monitor(region).DescribeAlarmHistories(req)
        items = getattr(resp, "Histories", None) or []
        alarms = []
        for a in items:
            alarms.append(
                {
                    "alarm_id": getattr(a, "AlarmId", None),
                    "alarm_status": getattr(a, "AlarmStatus", None),
                    "alarm_type": getattr(a, "AlarmType", None),
                    "content": getattr(a, "Content", None),
                    "first_occur_time": getattr(a, "FirstOccurTime", None),
                    "last_occur_time": getattr(a, "LastOccurTime", None),
                    "project_id": getattr(a, "ProjectId", None),
                    "monitor_type": getattr(a, "MonitorType", None),
                    "namespace": getattr(a, "Namespace", None),
                    "metric_name": getattr(a, "MetricName", None),
                }
            )
        return {
            "region": region,
            "total": getattr(resp, "TotalCount", len(alarms)),
            "alarms": alarms,
        }

    def _live_list_regions(self) -> dict[str, Any]:
        region = self._effective_region()
        req = self._cvm_request("DescribeRegionsRequest")
        resp = self._ensure_cvm(region).DescribeRegions(req)
        items = getattr(resp, "RegionSet", None) or []
        regions = []
        for r in items:
            regions.append(
                {
                    "region": getattr(r, "Region", None),
                    "region_name": getattr(r, "RegionName", None),
                    "region_state": getattr(r, "RegionState", None),
                }
            )
        return {"regions": regions, "total": getattr(resp, "TotalCount", len(regions))}

    def _live_list_zones(self, params: dict[str, Any]) -> dict[str, Any]:
        region = self._effective_region(params)
        req = self._cvm_request("DescribeZonesRequest")
        resp = self._ensure_cvm(region).DescribeZones(req)
        items = getattr(resp, "ZoneSet", None) or []
        zones = []
        for z in items:
            zones.append(
                {
                    "zone": getattr(z, "Zone", None),
                    "zone_name": getattr(z, "ZoneName", None),
                    "zone_id": getattr(z, "ZoneId", None),
                    "zone_state": getattr(z, "ZoneState", None),
                }
            )
        return {
            "region": region,
            "zones": zones,
            "total": getattr(resp, "TotalCount", len(zones)),
        }

    # ------------------------------------------------------------------ stub

    def _stub_execute(self, action: CloudAction) -> ActionResult:
        region = self._effective_region(action.params)
        data: dict[str, Any]
        if action.name == "describe_instances":
            data = {
                "region": region,
                "total": 2,
                "instances": [
                    {
                        "instance_id": "ins-stub0001",
                        "instance_name": "api-stub",
                        "instance_state": "RUNNING",
                        "instance_type": "S5.MEDIUM4",
                        "zone": f"{region}-1",
                        "private_ip_addresses": ["10.0.0.8"],
                        "public_ip_addresses": [],
                        "cpu": 2,
                        "memory": 4,
                    },
                    {
                        "instance_id": "ins-stub0002",
                        "instance_name": "worker-stub",
                        "instance_state": "STOPPED",
                        "instance_type": "S5.LARGE8",
                        "zone": f"{region}-2",
                        "private_ip_addresses": ["10.0.0.9"],
                        "public_ip_addresses": ["1.2.3.4"],
                        "cpu": 4,
                        "memory": 8,
                    },
                ],
                "mode": "stub",
            }
        elif action.name == "describe_instance":
            iid = action.params.get("instance_id") or "ins-stub0001"
            data = {
                "region": region,
                "instance": {
                    "instance_id": iid,
                    "instance_name": "api-stub",
                    "instance_state": "RUNNING",
                    "instance_type": "S5.MEDIUM4",
                    "zone": f"{region}-1",
                    "private_ip_addresses": ["10.0.0.8"],
                    "public_ip_addresses": [],
                    "cpu": 2,
                    "memory": 4,
                },
                "mode": "stub",
            }
        elif action.name == "list_clusters":
            data = {
                "region": region,
                "total": 1,
                "clusters": [
                    {
                        "cluster_id": "cls-stub0001",
                        "cluster_name": "prod-tke",
                        "cluster_type": "MANAGED_CLUSTER",
                        "cluster_status": "Running",
                        "cluster_version": "1.28.3",
                        "cluster_os": "tlinux",
                        "cluster_description": "stub TKE cluster",
                    }
                ],
                "mode": "stub",
            }
        elif action.name == "describe_cluster":
            cid = action.params.get("cluster_id") or "cls-stub0001"
            data = {
                "region": region,
                "cluster": {
                    "cluster_id": cid,
                    "cluster_name": "prod-tke",
                    "cluster_type": "MANAGED_CLUSTER",
                    "cluster_status": "Running",
                    "cluster_version": "1.28.3",
                    "cluster_os": "tlinux",
                    "cluster_description": "stub TKE cluster",
                },
                "mode": "stub",
            }
        elif action.name == "get_monitor_data":
            data = {
                "region": region,
                "namespace": action.params.get("namespace", "QCE/CVM"),
                "metric": action.params.get("metric", "CPUUsage"),
                "period": int(action.params.get("period", 60)),
                "start_time": "2026-12-01T00:00:00+08:00",
                "end_time": "2026-12-01T01:00:00+08:00",
                "datapoints": [
                    {
                        "dimensions": [{"Name": "InstanceId", "Value": "ins-stub0001"}],
                        "timestamps": [1764547200, 1764547260],
                        "values": [12.5, 48.0],
                    }
                ],
                "mode": "stub",
            }
        elif action.name == "describe_alarms":
            data = {
                "region": region,
                "total": 1,
                "alarms": [
                    {
                        "alarm_id": "alarm-stub-1",
                        "alarm_status": "ALARM",
                        "alarm_type": "METRIC",
                        "content": "CPUUsage > 80",
                        "first_occur_time": "2026-12-01T00:10:00+08:00",
                        "last_occur_time": "2026-12-01T00:20:00+08:00",
                        "project_id": 0,
                        "monitor_type": "MT_QCE",
                        "namespace": "QCE/CVM",
                        "metric_name": "CPUUsage",
                    }
                ],
                "mode": "stub",
            }
        elif action.name == "list_regions":
            data = {
                "regions": [
                    {
                        "region": "ap-guangzhou",
                        "region_name": "华南地区(广州)",
                        "region_state": "AVAILABLE",
                    },
                    {
                        "region": "ap-shanghai",
                        "region_name": "华东地区(上海)",
                        "region_state": "AVAILABLE",
                    },
                ],
                "total": 2,
                "mode": "stub",
            }
        elif action.name == "list_zones":
            data = {
                "region": region,
                "zones": [
                    {
                        "zone": f"{region}-1",
                        "zone_name": f"{region}-1",
                        "zone_id": "100001",
                        "zone_state": "AVAILABLE",
                    },
                    {
                        "zone": f"{region}-2",
                        "zone_name": f"{region}-2",
                        "zone_id": "100002",
                        "zone_state": "AVAILABLE",
                    },
                ],
                "total": 2,
                "mode": "stub",
            }
        else:
            return ActionResult(
                ok=False,
                provider=self.provider,
                action=action.name,
                error=f"unknown action: {action.name}",
                stub=True,
            )
        return ActionResult(
            ok=True,
            provider=self.provider,
            action=action.name,
            data=data,
            stub=True,
            evidence={
                "provider": self.provider,
                "action": action.name,
                "stub": True,
                "mode": "stub",
            },
        )
