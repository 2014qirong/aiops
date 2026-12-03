"""Pluggable planner — rules heuristics by default, optional LLM backend.

``plan_actions`` is the stable graph contract. Without an API key (or when
``AIOPS_PLANNER_MODE=rules`` / forced for eval·shadow) it uses keyword
heuristics. With a key and optional ``.[llm]`` extra it can call an
OpenAI-compatible model and fall back to rules on any failure.
"""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator

from aiops_agent.adapters.registry import AdapterRegistry, DEFAULT_REGISTRY

ENV_PLANNER_MODE = "AIOPS_PLANNER_MODE"


@dataclass
class PlanStep:
    """One step in an optional multi-step plan."""

    provider: str
    action: str
    params: dict[str, Any] = field(default_factory=dict)
    rationale: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "action": self.action,
            "params": self.params,
            "rationale": self.rationale,
        }


@dataclass
class Plan:
    provider: str
    action: str
    params: dict[str, Any]
    rationale: str
    confidence: float
    steps: list[PlanStep] | None = None
    backend: str = "rules"  # "rules" | "llm"

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "provider": self.provider,
            "action": self.action,
            "params": self.params,
            "rationale": self.rationale,
            "confidence": self.confidence,
            "backend": self.backend,
        }
        if self.steps:
            data["steps"] = [s.to_dict() for s in self.steps]
        return data


_PROVIDER_HINTS: list[tuple[str, list[str]]] = [
    ("aws", ["aws", "cloudwatch", "ecs", "asg", "ec2", "alb", "elb", "eks", "load balancer"]),
    ("azure", ["azure", "app service", "aks vm", "microsoft cloud"]),
    ("gcp", ["gcp", "gke", "cloud monitoring", "mig", "google cloud"]),
    (
        "tencent",
        [
            "tencent",
            "qcloud",
            "腾讯云",
            "腾讯",
            "cvm",
            "tke",
            "cloud monitor",
            "云监控",
        ],
    ),
    (
        "k8s",
        [
            "k8s",
            "kubernetes",
            "pod",
            "deployment",
            "namespace",
            "kubectl",
            "crashloop",
            "service",
            "node",
            "logs",
        ],
    ),
]


def _detect_provider(text: str) -> str:
    lower = text.lower()
    scores: dict[str, int] = {}
    for provider, hints in _PROVIDER_HINTS:
        scores[provider] = sum(1 for h in hints if h in lower)
    best = max(scores, key=scores.get)  # type: ignore[arg-type]
    if scores[best] == 0:
        return "k8s"  # default ops surface when unspecified
    return best


def _extract_name(text: str, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        m = re.search(rf"(?i)\b{key}\s+([a-zA-Z0-9][\w.-]*)", text)
        if m:
            return m.group(1)
    return None


def plan_actions_rules(
    text: str,
    *,
    registry: AdapterRegistry | None = None,
    error_context: str | None = None,
) -> Plan:
    """Produce a single next action from natural-language ops intent (heuristics)."""
    registry = registry or DEFAULT_REGISTRY
    lower = text.lower()
    if error_context:
        lower = f"{lower} | prior_error: {error_context.lower()}"

    provider = _detect_provider(lower)
    namespace = _extract_name(text, ("namespace", "ns")) or "default"
    deployment = _extract_name(text, ("deployment", "deploy", "service", "svc"))
    params: dict[str, Any] = {"namespace": namespace}
    if deployment:
        params["name"] = deployment

    # Mutating intents first
    if any(w in lower for w in ("restart", "rollout restart", "recycle")):
        if provider == "aws":
            return Plan("aws", "restart_ecs_service", {"cluster": "default", "service": deployment or "api"}, "restart intent → ECS", 0.8)
        if provider == "azure":
            return Plan("azure", "restart_vm", {"resource_group": "rg", "vm_name": deployment or "app-vm"}, "restart intent → VM", 0.75)
        if provider == "gcp":
            return Plan(
                "gcp",
                "restart_gke_deployment",
                {"namespace": namespace, "deployment": deployment or "api"},
                "restart intent → GKE",
                0.8,
            )
        return Plan("k8s", "restart_deployment", params | {"name": deployment or "api"}, "restart intent → Deployment", 0.85)

    if any(w in lower for w in ("scale", "replicas", "capacity")):
        if provider == "aws":
            return Plan("aws", "scale_asg", {"asg": deployment or "web-asg", "desired": 2}, "scale intent → ASG", 0.8)
        if provider == "azure":
            return Plan("azure", "scale_app_service", {"plan": "prod-plan", "instances": 2}, "scale intent → App Service", 0.75)
        if provider == "gcp":
            return Plan("gcp", "resize_mig", {"mig": deployment or "web-mig", "size": 2}, "scale intent → MIG", 0.75)
        return Plan(
            "k8s",
            "scale_deployment",
            params | {"name": deployment or "api", "replicas": 2},
            "scale intent → Deployment",
            0.85,
        )

    if "delete" in lower and "pod" in lower:
        pod = _extract_name(text, ("pod",)) or "api-7d9f"
        return Plan("k8s", "delete_pod", {"namespace": namespace, "name": pod}, "delete pod intent", 0.9)

    # Read intents
    if provider == "aws":
        if "alarm" in lower:
            return Plan("aws", "describe_alarms", {}, "CloudWatch alarms", 0.9)
        if any(w in lower for w in ("metric", "cpuutilization", "cloudwatch")) and "alarm" not in lower:
            return Plan(
                "aws",
                "get_metric_stats",
                {"namespace": "AWS/EC2", "metric": "CPUUtilization"},
                "AWS metrics",
                0.85,
            )
        if any(w in lower for w in ("load balancer", "alb", "elb", "nlb")):
            return Plan("aws", "describe_load_balancers", {}, "ELBv2 load balancers", 0.85)
        if "eks" in lower and any(w in lower for w in ("describe", "status", "show", "detail")):
            cluster = _extract_name(text, ("cluster", "eks")) or "demo-eks"
            return Plan("aws", "describe_eks_cluster", {"name": cluster}, "describe EKS cluster", 0.85)
        if "eks" in lower:
            return Plan("aws", "list_eks_clusters", {}, "list EKS clusters", 0.8)
        if any(w in lower for w in ("ec2", "instance")):
            return Plan("aws", "describe_instances", {}, "EC2 instances", 0.85)
        return Plan("aws", "get_metric_stats", {"namespace": "AWS/EC2", "metric": "CPUUtilization"}, "AWS metrics", 0.7)

    if provider == "azure":
        if "alert" in lower:
            return Plan("azure", "list_alerts", {}, "Azure alerts", 0.9)
        return Plan("azure", "get_metrics", {"metric": "Percentage CPU"}, "Azure metrics", 0.7)

    if provider == "gcp":
        if "incident" in lower:
            return Plan("gcp", "list_incidents", {}, "GCP incidents", 0.9)
        return Plan("gcp", "query_timeseries", {}, "GCP timeseries", 0.7)

    if provider == "tencent":
        region = _extract_name(text, ("region",)) or "[REDACTED]"
        if any(w in lower for w in ("alarm", "告警")):
            return Plan(
                "tencent",
                "describe_alarms",
                {"region": region, "limit": 20},
                "Tencent Cloud Monitor alarms",
                0.9,
            )
        if any(w in lower for w in ("metric", "monitor", "监控", "cpu")):
            return Plan(
                "tencent",
                "get_monitor_data",
                {
                    "region": region,
                    "namespace": "QCE/CVM",
                    "metric": "CPUUsage",
                    "period": 60,
                },
                "Tencent Cloud Monitor metrics",
                0.85,
            )
        if any(w in lower for w in ("zone", "可用区")):
            return Plan("tencent", "list_zones", {"region": region}, "Tencent zones", 0.85)
        if any(w in lower for w in ("regions", "地域列表", "list region")):
            return Plan("tencent", "list_regions", {}, "Tencent regions", 0.85)
        if any(w in lower for w in ("tke", "cluster", "集群")):
            # Plural / list intents stay on list_clusters.
            if any(w in lower for w in ("clusters", "list", "列出", "列表")) and "describe" not in lower:
                return Plan(
                    "tencent",
                    "list_clusters",
                    {"region": region, "limit": 20},
                    "TKE list clusters",
                    0.9,
                )
            cluster = _extract_name(text, ("cluster", "clusterid", "集群"))
            if (
                cluster
                and cluster.lower() not in {"list", "all", "the"}
                and any(w in lower for w in ("describe", "status", "详情", "show"))
            ):
                return Plan(
                    "tencent",
                    "describe_cluster",
                    {"region": region, "cluster_id": cluster},
                    "TKE describe cluster",
                    0.9,
                )
            return Plan(
                "tencent",
                "list_clusters",
                {"region": region, "limit": 20},
                "TKE list clusters",
                0.9,
            )
        # Prefer list when the prompt talks about instances (plural) / CVM inventory.
        if any(w in lower for w in ("instances", "cvm", "云服务器")) and not re.search(
            r"(?i)\binstance\s+(ins-|i-|[a-z0-9-]{8,})", lower
        ):
            return Plan(
                "tencent",
                "describe_instances",
                {"region": region, "limit": 20},
                "CVM describe instances",
                0.85,
            )
        instance = _extract_name(text, ("instance", "instanceid"))
        if (
            instance
            and instance.lower() not in {"list", "all", "the", "instances"}
            and any(w in lower for w in ("describe", "status", "详情", "show"))
        ):
            return Plan(
                "tencent",
                "describe_instance",
                {"region": region, "instance_id": instance},
                "CVM describe instance",
                0.9,
            )
        return Plan(
            "tencent",
            "describe_instances",
            {"region": region, "limit": 20},
            "CVM describe instances",
            0.8,
        )

    # k8s reads (more specific intents before the default get_pods)
    if any(w in lower for w in ("event", "warning", "backoff")):
        return Plan("k8s", "get_events", {"namespace": namespace}, "K8s events", 0.85)
    if any(w in lower for w in ("log", "logs", "tail")) and "pod" in lower:
        pod = _extract_name(text, ("pod",)) or "api-7d9f"
        return Plan(
            "k8s",
            "get_logs",
            {"namespace": namespace, "name": pod, "tail_lines": 100},
            "K8s pod logs",
            0.85,
        )
    # Require plural "namespaces" so "pods in namespace X" still maps to get_pods.
    if "namespaces" in lower and any(w in lower for w in ("list", "all", "show", "get")):
        return Plan("k8s", "list_namespaces", {}, "list namespaces", 0.85)
    if "node" in lower and "pod" not in lower and any(
        w in lower for w in ("list", "show", "get", "status")
    ):
        return Plan("k8s", "get_nodes", {}, "list nodes", 0.85)
    if any(w in lower for w in ("service", "svc")) and "pod" not in lower and any(
        w in lower for w in ("list", "show", "get", "status")
    ):
        return Plan("k8s", "get_services", {"namespace": namespace}, "list services", 0.85)
    if "deployment" in lower and any(w in lower for w in ("list", "get")) and "describe" not in lower:
        return Plan("k8s", "get_deployments", {"namespace": namespace}, "list deployments", 0.85)
    if "deployment" in lower and any(w in lower for w in ("describe", "status", "show")):
        return Plan(
            "k8s",
            "describe_deployment",
            params | {"name": deployment or "api"},
            "describe deployment",
            0.85,
        )
    return Plan("k8s", "get_pods", {"namespace": namespace}, "default: inspect pods", 0.7)


@contextmanager
def force_rules_planner_mode() -> Iterator[None]:
    """Temporarily force ``AIOPS_PLANNER_MODE=rules`` (used by eval / shadow)."""
    previous = os.environ.get(ENV_PLANNER_MODE)
    os.environ[ENV_PLANNER_MODE] = "rules"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(ENV_PLANNER_MODE, None)
        else:
            os.environ[ENV_PLANNER_MODE] = previous


def plan_actions(
    text: str,
    *,
    registry: AdapterRegistry | None = None,
    error_context: str | None = None,
    completion_fn: Any | None = None,
) -> Plan:
    """Stable planner entry used by the graph.

    Selects LLM when enabled + keyed; otherwise (and on any LLM failure) uses
    the deterministic rules backend. Golden / shadow harnesses call
    ``force_rules_planner_mode`` so regressions stay offline.
    """
    # Lazy import avoids a circular dependency with llm_planner.
    from aiops_agent.graph.llm_planner import plan_actions_with_fallback

    return plan_actions_with_fallback(
        text,
        registry=registry,
        error_context=error_context,
        completion_fn=completion_fn,
    )
