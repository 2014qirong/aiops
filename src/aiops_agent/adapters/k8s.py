"""Kubernetes platform adapter — live reads when kubeconfig / in-cluster is available.

Write / mutate actions stay deterministic stubs in this release (HITL path only).
Force stub with ``AIOPS_K8S_MODE=stub`` so CI / ``--eval`` / ``--shadow`` stay offline.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from aiops_agent.adapters.base import ActionResult, ActionRisk, CloudAction, CloudAdapter

# Bounded log tail defaults (live path only).
_DEFAULT_LOG_TAIL = 100
_MAX_LOG_TAIL = 500

_INCLUSTER_TOKEN = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")


def _env_mode() -> str | None:
    raw = os.environ.get("AIOPS_K8S_MODE", "").strip().lower()
    if raw in ("live", "stub"):
        return raw
    return None


def _kubeconfig_path() -> Path | None:
    kubeconfig = os.environ.get("KUBECONFIG")
    if kubeconfig:
        path = Path(kubeconfig).expanduser()
        if path.exists():
            return path
    default = Path.home() / ".kube" / "config"
    if default.exists():
        return default
    return None


def _incluster_available() -> bool:
    return _INCLUSTER_TOKEN.exists()


def _kubernetes_importable() -> bool:
    try:
        import kubernetes  # noqa: F401
    except ImportError:
        return False
    return True


@contextmanager
def force_k8s_stub_mode() -> Iterator[None]:
    """Temporarily force ``AIOPS_K8S_MODE=stub`` (used by eval / shadow)."""
    previous = os.environ.get("AIOPS_K8S_MODE")
    os.environ["AIOPS_K8S_MODE"] = "stub"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("AIOPS_K8S_MODE", None)
        else:
            os.environ["AIOPS_K8S_MODE"] = previous


class K8sAdapter(CloudAdapter):
    provider = "k8s"

    def __init__(
        self,
        *,
        core_v1: Any | None = None,
        apps_v1: Any | None = None,
    ) -> None:
        """Optional API clients enable unit tests without a real cluster."""
        self._core_v1 = core_v1
        self._apps_v1 = apps_v1

    def available(self) -> bool:
        """True when kubeconfig or in-cluster service-account credentials exist."""
        return _kubeconfig_path() is not None or _incluster_available()

    def resolve_mode(self) -> str:
        """Return ``live`` or ``stub``.

        - ``AIOPS_K8S_MODE=stub`` → always stub
        - ``AIOPS_K8S_MODE=live`` → live when credentials (or injected clients) exist,
          else stub
        - unset (auto) → live when credentials exist **and** the ``kubernetes``
          package is importable (or clients were injected); otherwise stub

        Eval / Shadow force ``stub`` so a local kubeconfig never breaks golden runs.
        """
        forced = _env_mode()
        if forced == "stub":
            return "stub"
        if self._has_injected_clients():
            return "live"
        if forced == "live":
            return "live" if self.available() else "stub"
        # auto
        if self.available() and _kubernetes_importable():
            return "live"
        return "stub"

    def _has_injected_clients(self) -> bool:
        return self._core_v1 is not None or self._apps_v1 is not None

    def list_actions(self) -> list[CloudAction]:
        return [
            CloudAction(
                name="get_pods",
                risk=ActionRisk.READ,
                description="List pods in a namespace",
                params={"namespace": "default"},
            ),
            CloudAction(
                name="get_deployments",
                risk=ActionRisk.READ,
                description="List Deployments in a namespace",
                params={"namespace": "default"},
            ),
            CloudAction(
                name="describe_deployment",
                risk=ActionRisk.LOW,
                description="Describe a Deployment",
                params={"namespace": "default", "name": ""},
            ),
            CloudAction(
                name="get_services",
                risk=ActionRisk.READ,
                description="List Services in a namespace",
                params={"namespace": "default"},
            ),
            CloudAction(
                name="get_nodes",
                risk=ActionRisk.READ,
                description="List cluster nodes",
                params={},
            ),
            CloudAction(
                name="get_events",
                risk=ActionRisk.READ,
                description="List recent warning events",
                params={"namespace": "default"},
            ),
            CloudAction(
                name="get_logs",
                risk=ActionRisk.READ,
                description="Tail pod container logs (bounded)",
                params={"namespace": "default", "name": "", "tail_lines": _DEFAULT_LOG_TAIL},
            ),
            CloudAction(
                name="list_namespaces",
                risk=ActionRisk.READ,
                description="List namespaces",
                params={},
            ),
            CloudAction(
                name="restart_deployment",
                risk=ActionRisk.HIGH,
                description="Rollout restart a Deployment (stub only; no live mutate)",
                mutating=True,
                params={"namespace": "default", "name": ""},
            ),
            CloudAction(
                name="scale_deployment",
                risk=ActionRisk.HIGH,
                description="Scale a Deployment (stub only; no live mutate)",
                mutating=True,
                params={"namespace": "default", "name": "", "replicas": 1},
            ),
            CloudAction(
                name="delete_pod",
                risk=ActionRisk.HIGH,
                description="Delete a pod (stub only; no live mutate)",
                mutating=True,
                params={"namespace": "default", "name": ""},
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
                error=f"live k8s error: {exc}",
                stub=False,
                evidence={
                    "provider": self.provider,
                    "action": action.name,
                    "stub": False,
                    "mode": "live",
                },
            )

    # ------------------------------------------------------------------ clients

    def _ensure_clients(self) -> tuple[Any, Any]:
        if self._core_v1 is not None and self._apps_v1 is not None:
            return self._core_v1, self._apps_v1
        if self._core_v1 is not None:
            return self._core_v1, self._apps_v1
        if self._apps_v1 is not None:
            return self._core_v1, self._apps_v1

        try:
            from kubernetes import client, config
        except ImportError as exc:  # pragma: no cover - exercised when optional dep missing
            raise RuntimeError(
                "kubernetes package is required for live mode; "
                "install with: pip install 'noops-cloud[k8s]' "
                "or set AIOPS_K8S_MODE=stub"
            ) from exc

        kubeconfig = _kubeconfig_path()
        if kubeconfig is not None:
            config.load_kube_config(config_file=str(kubeconfig))
        elif _incluster_available():
            config.load_incluster_config()
        else:
            raise RuntimeError("no kubeconfig or in-cluster credentials available")

        core = client.CoreV1Api()
        apps = client.AppsV1Api()
        self._core_v1 = core
        self._apps_v1 = apps
        return core, apps

    def _core(self) -> Any:
        core, _ = self._ensure_clients()
        if core is None:
            raise RuntimeError("CoreV1Api client is not available")
        return core

    def _apps(self) -> Any:
        _, apps = self._ensure_clients()
        if apps is None:
            raise RuntimeError("AppsV1Api client is not available")
        return apps

    # ------------------------------------------------------------------ live

    def _live_execute(self, action: CloudAction) -> ActionResult:
        ns = action.params.get("namespace", "default")
        handlers = {
            "get_pods": lambda: self._live_get_pods(ns),
            "get_deployments": lambda: self._live_get_deployments(ns),
            "describe_deployment": lambda: self._live_describe_deployment(
                ns, str(action.params.get("name") or "")
            ),
            "get_services": lambda: self._live_get_services(ns),
            "get_nodes": self._live_get_nodes,
            "get_events": lambda: self._live_get_events(ns),
            "get_logs": lambda: self._live_get_logs(action.params),
            "list_namespaces": self._live_list_namespaces,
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

    def _live_get_pods(self, namespace: str) -> dict[str, Any]:
        items = self._core().list_namespaced_pod(namespace=namespace).items or []
        pods = []
        for pod in items:
            statuses = pod.status.container_statuses or []
            restarts = sum(int(cs.restart_count or 0) for cs in statuses)
            phase = (pod.status.phase if pod.status else None) or "Unknown"
            waiting = None
            for cs in statuses:
                if cs.state and cs.state.waiting and cs.state.waiting.reason:
                    waiting = cs.state.waiting.reason
                    break
            pods.append(
                {
                    "name": pod.metadata.name if pod.metadata else "",
                    "namespace": pod.metadata.namespace if pod.metadata else namespace,
                    "status": waiting or phase,
                    "phase": phase,
                    "restarts": restarts,
                    "node": pod.spec.node_name if pod.spec else None,
                }
            )
        return {"namespace": namespace, "pods": pods}

    def _live_get_deployments(self, namespace: str) -> dict[str, Any]:
        items = self._apps().list_namespaced_deployment(namespace=namespace).items or []
        deployments = []
        for dep in items:
            status = dep.status
            deployments.append(
                {
                    "name": dep.metadata.name if dep.metadata else "",
                    "namespace": dep.metadata.namespace if dep.metadata else namespace,
                    "replicas": {
                        "desired": int(dep.spec.replicas or 0) if dep.spec else 0,
                        "ready": int(status.ready_replicas or 0) if status else 0,
                        "available": int(status.available_replicas or 0) if status else 0,
                        "unavailable": int(status.unavailable_replicas or 0) if status else 0,
                    },
                }
            )
        return {"namespace": namespace, "deployments": deployments}

    def _live_describe_deployment(self, namespace: str, name: str) -> dict[str, Any]:
        if not name:
            raise ValueError("describe_deployment requires params.name")
        dep = self._apps().read_namespaced_deployment(name=name, namespace=namespace)
        status = dep.status
        return {
            "name": dep.metadata.name if dep.metadata else name,
            "namespace": dep.metadata.namespace if dep.metadata else namespace,
            "replicas": {
                "desired": int(dep.spec.replicas or 0) if dep.spec else 0,
                "ready": int(status.ready_replicas or 0) if status else 0,
                "available": int(status.available_replicas or 0) if status else 0,
                "unavailable": int(status.unavailable_replicas or 0) if status else 0,
            },
            "labels": dict(dep.metadata.labels or {}) if dep.metadata else {},
            "selector": dict(dep.spec.selector.match_labels or {})
            if dep.spec and dep.spec.selector
            else {},
        }

    def _live_get_services(self, namespace: str) -> dict[str, Any]:
        items = self._core().list_namespaced_service(namespace=namespace).items or []
        services = []
        for svc in items:
            ports = []
            for p in (svc.spec.ports or []) if svc.spec else []:
                ports.append(
                    {
                        "name": p.name,
                        "port": p.port,
                        "target_port": str(p.target_port) if p.target_port is not None else None,
                        "protocol": p.protocol,
                    }
                )
            services.append(
                {
                    "name": svc.metadata.name if svc.metadata else "",
                    "namespace": svc.metadata.namespace if svc.metadata else namespace,
                    "type": svc.spec.type if svc.spec else None,
                    "cluster_ip": svc.spec.cluster_ip if svc.spec else None,
                    "ports": ports,
                }
            )
        return {"namespace": namespace, "services": services}

    def _live_get_nodes(self) -> dict[str, Any]:
        items = self._core().list_node().items or []
        nodes = []
        for node in items:
            conditions = {
                c.type: c.status for c in (node.status.conditions or []) if node.status
            }
            nodes.append(
                {
                    "name": node.metadata.name if node.metadata else "",
                    "ready": conditions.get("Ready"),
                    "conditions": conditions,
                    "labels": dict(node.metadata.labels or {}) if node.metadata else {},
                }
            )
        return {"nodes": nodes}

    def _live_get_events(self, namespace: str) -> dict[str, Any]:
        items = self._core().list_namespaced_event(namespace=namespace).items or []
        events = []
        for ev in items:
            involved = ev.involved_object
            obj = None
            if involved is not None:
                kind = (involved.kind or "").lower()
                obj = f"{kind}/{involved.name}" if involved.name else kind
            events.append(
                {
                    "type": ev.type,
                    "reason": ev.reason,
                    "object": obj,
                    "message": ev.message,
                    "count": ev.count,
                    "last_timestamp": str(ev.last_timestamp) if ev.last_timestamp else None,
                }
            )
        # Prefer warnings first, then truncate to keep payloads bounded.
        events.sort(key=lambda e: (0 if e.get("type") == "Warning" else 1, e.get("reason") or ""))
        return {"namespace": namespace, "events": events[:100]}

    def _live_get_logs(self, params: dict[str, Any]) -> dict[str, Any]:
        namespace = params.get("namespace", "default")
        name = str(params.get("name") or params.get("pod") or "")
        if not name:
            raise ValueError("get_logs requires params.name (pod)")
        try:
            tail = int(params.get("tail_lines", _DEFAULT_LOG_TAIL))
        except (TypeError, ValueError):
            tail = _DEFAULT_LOG_TAIL
        tail = max(1, min(tail, _MAX_LOG_TAIL))
        container = params.get("container")
        kwargs: dict[str, Any] = {"name": name, "namespace": namespace, "tail_lines": tail}
        if container:
            kwargs["container"] = container
        text = self._core().read_namespaced_pod_log(**kwargs)
        lines = (text or "").splitlines()
        return {
            "namespace": namespace,
            "name": name,
            "container": container,
            "tail_lines": tail,
            "line_count": len(lines),
            "logs": "\n".join(lines),
        }

    def _live_list_namespaces(self) -> dict[str, Any]:
        items = self._core().list_namespace().items or []
        namespaces = []
        for ns in items:
            namespaces.append(
                {
                    "name": ns.metadata.name if ns.metadata else "",
                    "status": ns.status.phase if ns.status else None,
                }
            )
        return {"namespaces": namespaces}

    # ------------------------------------------------------------------ stub

    def _stub_execute(self, action: CloudAction, *, force_stub: bool) -> ActionResult:
        stub = True if force_stub else not self.available()
        ns = action.params.get("namespace", "default")
        data: dict[str, Any]
        if action.name == "get_pods":
            data = {
                "namespace": ns,
                "pods": [
                    {"name": "api-7d9f", "status": "CrashLoopBackOff", "restarts": 12},
                    {"name": "api-7d9f-b", "status": "Running", "restarts": 0},
                ],
                "mode": "stub",
            }
        elif action.name == "get_deployments":
            data = {
                "namespace": ns,
                "deployments": [
                    {
                        "name": "api",
                        "namespace": ns,
                        "replicas": {
                            "desired": 2,
                            "ready": 1,
                            "available": 1,
                            "unavailable": 1,
                        },
                    }
                ],
                "mode": "stub",
            }
        elif action.name == "get_events":
            data = {
                "namespace": ns,
                "events": [
                    {
                        "type": "Warning",
                        "reason": "BackOff",
                        "object": "pod/api-7d9f",
                        "message": "Back-off restarting failed container",
                    }
                ],
                "mode": "stub",
            }
        elif action.name == "describe_deployment":
            data = {
                "name": action.params.get("name", "api"),
                "namespace": ns,
                "replicas": {"desired": 2, "ready": 1, "unavailable": 1},
                "mode": "stub",
            }
        elif action.name == "get_services":
            data = {
                "namespace": ns,
                "services": [
                    {
                        "name": "api",
                        "namespace": ns,
                        "type": "ClusterIP",
                        "cluster_ip": "10.0.0.10",
                        "ports": [{"name": "http", "port": 80, "target_port": "8080", "protocol": "TCP"}],
                    }
                ],
                "mode": "stub",
            }
        elif action.name == "get_nodes":
            data = {
                "nodes": [
                    {
                        "name": "node-1",
                        "ready": "True",
                        "conditions": {"Ready": "True"},
                        "labels": {"kubernetes.io/hostname": "node-1"},
                    }
                ],
                "mode": "stub",
            }
        elif action.name == "get_logs":
            pod = action.params.get("name") or action.params.get("pod") or "api-7d9f"
            data = {
                "namespace": ns,
                "name": pod,
                "container": action.params.get("container"),
                "tail_lines": int(action.params.get("tail_lines", _DEFAULT_LOG_TAIL)),
                "line_count": 2,
                "logs": "error: CrashLoopBackOff\nlistening on :8080",
                "mode": "stub",
            }
        elif action.name == "list_namespaces":
            data = {
                "namespaces": [
                    {"name": "default", "status": "Active"},
                    {"name": "kube-system", "status": "Active"},
                ],
                "mode": "stub",
            }
        elif action.name == "restart_deployment":
            data = {
                "name": action.params.get("name", "api"),
                "namespace": ns,
                "status": "rollout-restarted",
                "mode": "stub",
            }
        elif action.name == "scale_deployment":
            data = {
                "name": action.params.get("name", "api"),
                "namespace": ns,
                "replicas": action.params.get("replicas", 1),
                "status": "scaled",
                "mode": "stub",
            }
        elif action.name == "delete_pod":
            data = {
                "name": action.params.get("name", "api-7d9f"),
                "namespace": ns,
                "status": "deleted",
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
