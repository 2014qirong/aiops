"""AWS provider adapter — live reads when credentials exist.

Write / mutate actions stay deterministic stubs in this release (HITL path only).
Force stub with ``AIOPS_AWS_MODE=stub`` so CI / ``--eval`` / ``--shadow`` stay offline.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator

from aiops_agent.adapters.base import ActionResult, ActionRisk, CloudAction, CloudAdapter

# Bounded CloudWatch GetMetricStatistics defaults (live path only).
_DEFAULT_METRIC_PERIOD = 300
_DEFAULT_METRIC_HOURS = 1
_MAX_METRIC_DATAPOINTS = 50
_MAX_ALARM_ITEMS = 100
_MAX_INSTANCE_ITEMS = 100
_MAX_LB_ITEMS = 50


def _env_mode() -> str | None:
    raw = os.environ.get("AIOPS_AWS_MODE", "").strip().lower()
    if raw in ("live", "stub"):
        return raw
    return None


def _default_region() -> str:
    return (
        os.environ.get("AWS_DEFAULT_REGION")
        or os.environ.get("AWS_REGION")
        or "us-east-1"
    )


def _boto3_importable() -> bool:
    try:
        import boto3  # noqa: F401
    except ImportError:
        return False
    return True


@contextmanager
def force_aws_stub_mode() -> Iterator[None]:
    """Temporarily force ``AIOPS_AWS_MODE=stub`` (used by eval / shadow)."""
    previous = os.environ.get("AIOPS_AWS_MODE")
    os.environ["AIOPS_AWS_MODE"] = "stub"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("AIOPS_AWS_MODE", None)
        else:
            os.environ["AIOPS_AWS_MODE"] = previous


class AWSAdapter(CloudAdapter):
    provider = "aws"

    def __init__(
        self,
        *,
        session: Any | None = None,
        clients: dict[str, Any] | None = None,
    ) -> None:
        """Optional session / clients enable unit tests without real AWS calls."""
        self._session = session
        self._clients: dict[str, Any] = dict(clients or {})

    def available(self) -> bool:
        """True when common AWS credential env vars / profile / web identity exist.

        Does not log or return secret values — only presence checks.
        """
        return bool(
            os.environ.get("AWS_ACCESS_KEY_ID")
            or os.environ.get("AWS_PROFILE")
            or os.environ.get("AWS_WEB_IDENTITY_TOKEN_FILE")
        )

    def resolve_mode(self) -> str:
        """Return ``live`` or ``stub``.

        - ``AIOPS_AWS_MODE=stub`` → always stub
        - ``AIOPS_AWS_MODE=live`` → live when credentials (or injected clients) exist,
          else stub
        - unset (auto) → live when credentials exist **and** ``boto3`` is importable
          (or clients / session were injected); otherwise stub

        Eval / Shadow force ``stub`` so host credentials never break golden runs.
        """
        forced = _env_mode()
        if forced == "stub":
            return "stub"
        if self._has_injected_clients():
            return "live"
        if forced == "live":
            return "live" if self.available() else "stub"
        # auto
        if self.available() and _boto3_importable():
            return "live"
        return "stub"

    def _has_injected_clients(self) -> bool:
        return self._session is not None or bool(self._clients)

    def list_actions(self) -> list[CloudAction]:
        return [
            CloudAction(
                name="describe_alarms",
                risk=ActionRisk.READ,
                description="List CloudWatch alarms",
                params={"state_value": "", "max_records": _MAX_ALARM_ITEMS},
            ),
            CloudAction(
                name="get_metric_stats",
                risk=ActionRisk.READ,
                description="Fetch CloudWatch metric statistics (bounded)",
                params={
                    "namespace": "AWS/EC2",
                    "metric": "CPUUtilization",
                    "stat": "Average",
                    "period": _DEFAULT_METRIC_PERIOD,
                    "hours": _DEFAULT_METRIC_HOURS,
                },
            ),
            CloudAction(
                name="describe_instances",
                risk=ActionRisk.READ,
                description="List EC2 instances (DescribeInstances)",
                params={"max_results": _MAX_INSTANCE_ITEMS},
            ),
            CloudAction(
                name="list_eks_clusters",
                risk=ActionRisk.READ,
                description="List EKS clusters",
                params={"max_results": 50},
            ),
            CloudAction(
                name="describe_eks_cluster",
                risk=ActionRisk.READ,
                description="Describe one EKS cluster",
                params={"name": ""},
            ),
            CloudAction(
                name="describe_load_balancers",
                risk=ActionRisk.READ,
                description="List ELBv2 load balancers",
                params={"max_results": _MAX_LB_ITEMS},
            ),
            CloudAction(
                name="restart_ecs_service",
                risk=ActionRisk.HIGH,
                description="Force new deployment of an ECS service (stub only; no live mutate)",
                mutating=True,
                params={"cluster": "", "service": ""},
            ),
            CloudAction(
                name="scale_asg",
                risk=ActionRisk.HIGH,
                description="Update Auto Scaling Group desired capacity (stub only; no live mutate)",
                mutating=True,
                params={"asg": "", "desired": 1},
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
                error=f"live aws error: {exc}",
                stub=False,
                evidence={
                    "provider": self.provider,
                    "action": action.name,
                    "stub": False,
                    "mode": "live",
                },
            )

    # ------------------------------------------------------------------ clients

    def _client(self, service: str) -> Any:
        if service in self._clients:
            return self._clients[service]

        try:
            import boto3
        except ImportError as exc:  # pragma: no cover - exercised when optional dep missing
            raise RuntimeError(
                "boto3 package is required for live mode; "
                "install with: pip install 'noops-cloud[aws]' "
                "or set AIOPS_AWS_MODE=stub"
            ) from exc

        if self._session is not None:
            client = self._session.client(service, region_name=_default_region())
        else:
            # boto3 picks up AWS_ACCESS_KEY_ID / SECRET / SESSION_TOKEN / PROFILE
            # from the environment — never log those values.
            client = boto3.client(service, region_name=_default_region())
        self._clients[service] = client
        return client

    # ------------------------------------------------------------------ live

    def _live_execute(self, action: CloudAction) -> ActionResult:
        handlers: dict[str, Callable[[], dict[str, Any]]] = {
            "describe_alarms": lambda: self._live_describe_alarms(action.params),
            "get_metric_stats": lambda: self._live_get_metric_stats(action.params),
            "describe_instances": lambda: self._live_describe_instances(action.params),
            "list_eks_clusters": lambda: self._live_list_eks_clusters(action.params),
            "describe_eks_cluster": lambda: self._live_describe_eks_cluster(action.params),
            "describe_load_balancers": lambda: self._live_describe_load_balancers(action.params),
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
        data.setdefault("region", _default_region())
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

    def _live_describe_alarms(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            max_records = int(params.get("max_records", _MAX_ALARM_ITEMS))
        except (TypeError, ValueError):
            max_records = _MAX_ALARM_ITEMS
        max_records = max(1, min(max_records, _MAX_ALARM_ITEMS))

        kwargs: dict[str, Any] = {"MaxRecords": max_records}
        state = str(params.get("state_value") or "").strip().upper()
        if state in ("OK", "ALARM", "INSUFFICIENT_DATA"):
            kwargs["StateValue"] = state

        resp = self._client("cloudwatch").describe_alarms(**kwargs)
        alarms = []
        for alarm in resp.get("MetricAlarms") or []:
            alarms.append(
                {
                    "name": alarm.get("AlarmName"),
                    "state": alarm.get("StateValue"),
                    "namespace": alarm.get("Namespace"),
                    "metric": alarm.get("MetricName"),
                    "region": _default_region(),
                }
            )
        # Also surface composite alarms lightly (name + state only).
        for alarm in resp.get("CompositeAlarms") or []:
            alarms.append(
                {
                    "name": alarm.get("AlarmName"),
                    "state": alarm.get("StateValue"),
                    "namespace": None,
                    "metric": None,
                    "region": _default_region(),
                    "composite": True,
                }
            )
        return {"alarms": alarms[:max_records], "region": _default_region()}

    def _live_get_metric_stats(self, params: dict[str, Any]) -> dict[str, Any]:
        namespace = str(params.get("namespace") or "AWS/EC2")
        metric = str(params.get("metric") or params.get("metric_name") or "CPUUtilization")
        stat = str(params.get("stat") or "Average")
        try:
            period = int(params.get("period", _DEFAULT_METRIC_PERIOD))
        except (TypeError, ValueError):
            period = _DEFAULT_METRIC_PERIOD
        period = max(60, min(period, 3600))
        try:
            hours = int(params.get("hours", _DEFAULT_METRIC_HOURS))
        except (TypeError, ValueError):
            hours = _DEFAULT_METRIC_HOURS
        hours = max(1, min(hours, 24))

        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=hours)
        dimensions = params.get("dimensions") or []
        if isinstance(dimensions, dict):
            dimensions = [{"Name": k, "Value": str(v)} for k, v in dimensions.items()]

        resp = self._client("cloudwatch").get_metric_statistics(
            Namespace=namespace,
            MetricName=metric,
            StartTime=start,
            EndTime=end,
            Period=period,
            Statistics=[stat],
            Dimensions=list(dimensions),
        )
        datapoints = []
        for point in sorted(resp.get("Datapoints") or [], key=lambda p: p.get("Timestamp") or end):
            entry: dict[str, Any] = {
                "timestamp": point["Timestamp"].isoformat() if point.get("Timestamp") else None,
                "unit": point.get("Unit"),
            }
            if stat in point:
                entry[stat.lower()] = point[stat]
            elif "Average" in point:
                entry["avg"] = point["Average"]
            datapoints.append(entry)
            if len(datapoints) >= _MAX_METRIC_DATAPOINTS:
                break
        return {
            "namespace": namespace,
            "metric": metric,
            "stat": stat,
            "period": period,
            "hours": hours,
            "datapoints": datapoints,
            "region": _default_region(),
        }

    def _live_describe_instances(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            max_results = int(params.get("max_results", _MAX_INSTANCE_ITEMS))
        except (TypeError, ValueError):
            max_results = _MAX_INSTANCE_ITEMS
        max_results = max(1, min(max_results, _MAX_INSTANCE_ITEMS))

        # paginate lightly; stop once we hit the bound
        instances: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {}
        instance_ids = params.get("instance_ids")
        if instance_ids:
            kwargs["InstanceIds"] = list(instance_ids)

        paginator = None
        client = self._client("ec2")
        try:
            paginator = client.get_paginator("describe_instances")
        except Exception:  # noqa: BLE001 — fall back to single call (mocks often lack paginator)
            paginator = None

        pages: list[Any]
        if paginator is not None:
            pages = list(paginator.paginate(**kwargs))
        else:
            pages = [client.describe_instances(**kwargs)]

        for page in pages:
            for reservation in page.get("Reservations") or []:
                for inst in reservation.get("Instances") or []:
                    name = None
                    for tag in inst.get("Tags") or []:
                        if tag.get("Key") == "Name":
                            name = tag.get("Value")
                            break
                    instances.append(
                        {
                            "instance_id": inst.get("InstanceId"),
                            "name": name,
                            "state": (inst.get("State") or {}).get("Name"),
                            "instance_type": inst.get("InstanceType"),
                            "az": (inst.get("Placement") or {}).get("AvailabilityZone"),
                            "private_ip": inst.get("PrivateIpAddress"),
                            "public_ip": inst.get("PublicIpAddress"),
                        }
                    )
                    if len(instances) >= max_results:
                        return {"instances": instances, "region": _default_region()}
        return {"instances": instances, "region": _default_region()}

    def _live_list_eks_clusters(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            max_results = int(params.get("max_results", 50))
        except (TypeError, ValueError):
            max_results = 50
        max_results = max(1, min(max_results, 100))
        resp = self._client("eks").list_clusters(maxResults=max_results)
        clusters = list(resp.get("clusters") or [])[:max_results]
        return {"clusters": clusters, "region": _default_region()}

    def _live_describe_eks_cluster(self, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or params.get("cluster") or "").strip()
        if not name:
            raise ValueError("describe_eks_cluster requires params.name")
        resp = self._client("eks").describe_cluster(name=name)
        cluster = resp.get("cluster") or {}
        return {
            "name": cluster.get("name", name),
            "status": cluster.get("status"),
            "version": cluster.get("version"),
            "endpoint": cluster.get("endpoint"),
            "arn": cluster.get("arn"),
            "platform_version": cluster.get("platformVersion"),
            "region": _default_region(),
        }

    def _live_describe_load_balancers(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            max_results = int(params.get("max_results", _MAX_LB_ITEMS))
        except (TypeError, ValueError):
            max_results = _MAX_LB_ITEMS
        max_results = max(1, min(max_results, _MAX_LB_ITEMS))

        kwargs: dict[str, Any] = {}
        names = params.get("names") or params.get("load_balancer_names")
        arns = params.get("arns") or params.get("load_balancer_arns")
        if names:
            kwargs["Names"] = list(names)
        if arns:
            kwargs["LoadBalancerArns"] = list(arns)

        resp = self._client("elbv2").describe_load_balancers(**kwargs)
        load_balancers = []
        for lb in resp.get("LoadBalancers") or []:
            load_balancers.append(
                {
                    "name": lb.get("LoadBalancerName"),
                    "arn": lb.get("LoadBalancerArn"),
                    "type": lb.get("Type"),
                    "scheme": lb.get("Scheme"),
                    "state": (lb.get("State") or {}).get("Code"),
                    "dns_name": lb.get("DNSName"),
                    "vpc_id": lb.get("VpcId"),
                }
            )
            if len(load_balancers) >= max_results:
                break
        return {"load_balancers": load_balancers, "region": _default_region()}

    # ------------------------------------------------------------------ stub

    def _stub_execute(self, action: CloudAction, *, force_stub: bool) -> ActionResult:
        stub = True if force_stub else not self.available()
        region = _default_region()
        data: dict[str, Any]
        if action.name == "describe_alarms":
            data = {
                "alarms": [
                    {"name": "cpu-high", "state": "ALARM", "region": region},
                ],
                "region": region,
                "mode": "stub",
            }
        elif action.name == "get_metric_stats":
            data = {
                "metric": action.params.get("metric", "CPUUtilization"),
                "namespace": action.params.get("namespace", "AWS/EC2"),
                "datapoints": [{"avg": 87.2, "unit": "Percent"}],
                "region": region,
                "mode": "stub",
            }
        elif action.name == "describe_instances":
            data = {
                "instances": [
                    {
                        "instance_id": "i-0abc123",
                        "name": "api-stub",
                        "state": "running",
                        "instance_type": "t3.medium",
                        "az": f"{region}a",
                        "private_ip": "10.0.0.10",
                        "public_ip": None,
                    }
                ],
                "region": region,
                "mode": "stub",
            }
        elif action.name == "list_eks_clusters":
            data = {
                "clusters": ["demo-eks"],
                "region": region,
                "mode": "stub",
            }
        elif action.name == "describe_eks_cluster":
            name = action.params.get("name") or action.params.get("cluster") or "demo-eks"
            data = {
                "name": name,
                "status": "ACTIVE",
                "version": "1.29",
                "endpoint": "https://eks.example.local",
                "arn": f"arn:aws:eks:{region}:123456789012:cluster/{name}",
                "platform_version": "eks.1",
                "region": region,
                "mode": "stub",
            }
        elif action.name == "describe_load_balancers":
            data = {
                "load_balancers": [
                    {
                        "name": "demo-alb",
                        "arn": f"arn:aws:elasticloadbalancing:{region}:123456789012:loadbalancer/app/demo-alb/abc",
                        "type": "application",
                        "scheme": "internet-facing",
                        "state": "active",
                        "dns_name": "demo-alb.example.local",
                        "vpc_id": "vpc-stub",
                    }
                ],
                "region": region,
                "mode": "stub",
            }
        elif action.name == "restart_ecs_service":
            data = {
                "cluster": action.params.get("cluster", "default"),
                "service": action.params.get("service", "api"),
                "status": "DEPLOYMENT_TRIGGERED",
                "mode": "stub",
            }
        elif action.name == "scale_asg":
            data = {
                "asg": action.params.get("asg", "web-asg"),
                "desired": action.params.get("desired", 1),
                "status": "UPDATING",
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
