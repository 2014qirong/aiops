"""P0 accident runbook catalog — CrashLoop / OOM / disk / rollback / IAM."""

from __future__ import annotations

from typing import Any

from aiops_agent.runbooks.models import (
    DiagnosticStep,
    GatedWriteAction,
    RollbackRef,
    Runbook,
)

GENERIC_RUNBOOK_ID = "generic-manual"
GENERIC_FAULT_TYPE = "unknown"

# ---------------------------------------------------------------------------
# Typed runbooks (P0-4)
# ---------------------------------------------------------------------------

CRASHLOOP_RUNBOOK = Runbook(
    id="k8s-crashloop-backoff",
    fault_type="CrashLoopBackOff",
    title="CrashLoopBackOff triage",
    summary=(
        "Diagnose repeatedly restarting pods before any mutate; "
        "gate restart/delete behind HITL; keep rollout undo as rollback."
    ),
    diagnostic_reads=(
        DiagnosticStep(
            1,
            "k8s",
            "get_pods",
            "List pods and confirm CrashLoopBackOff / restart count",
            {"namespace": "default"},
        ),
        DiagnosticStep(
            2,
            "k8s",
            "get_events",
            "Inspect Warning events for probe / image / mount failures",
            {"namespace": "default"},
        ),
        DiagnosticStep(
            3,
            "k8s",
            "get_logs",
            "Tail crashing container logs for root cause",
            {"namespace": "default", "name": "api-7d9f", "tail_lines": 100},
        ),
        DiagnosticStep(
            4,
            "k8s",
            "describe_deployment",
            "Check rollout status and container image/tag",
            {"namespace": "default", "name": "api"},
        ),
    ),
    gated_writes=(
        GatedWriteAction(
            "k8s",
            "restart_deployment",
            "Rollout restart after root cause is understood",
            {"namespace": "default", "name": "api"},
            note="HITL required; do not restart blindly on crashloop",
        ),
        GatedWriteAction(
            "k8s",
            "delete_pod",
            "Delete a stuck crashing pod to force reschedule",
            {"namespace": "default", "name": "api-7d9f"},
            note="HITL required; prefer fix image/config over delete loops",
        ),
    ),
    rollback_refs=(
        RollbackRef(
            "rb-crashloop-rollout-undo",
            "Undo the last Deployment rollout if a bad image/config caused the loop",
            command_hint="kubectl rollout undo deployment/<name> -n <ns>",
            related_action="restart_deployment",
        ),
        RollbackRef(
            "rb-crashloop-prior-image",
            "Pin Deployment container image back to last known-good tag",
            command_hint="kubectl set image deployment/<name> <container>=<good-tag> -n <ns>",
            related_action="restart_deployment",
        ),
    ),
    operator_steps=(
        "Confirm CrashLoopBackOff via get_pods (restart count rising)",
        "Collect get_events + get_logs for the failing container",
        "Describe the owning Deployment; note image, probes, and recent rollout",
        "Only after diagnosis: request HITL for restart_deployment or delete_pod",
        "If a bad rollout caused the crashloop, apply rollback ref rb-crashloop-rollout-undo",
        "Escalate if MTTR budget is exceeded after one gated remediation attempt",
    ),
)

OOM_RUNBOOK = Runbook(
    id="k8s-oomkilled",
    fault_type="OOMKilled",
    title="OOMKilled memory pressure triage",
    summary=(
        "Confirm OOMKilled exits, correlate memory limits vs usage, "
        "then gate scale/restart; rollback memory limit changes if needed."
    ),
    diagnostic_reads=(
        DiagnosticStep(
            1,
            "k8s",
            "get_pods",
            "Find pods with OOMKilled / LastState reason",
            {"namespace": "default"},
        ),
        DiagnosticStep(
            2,
            "k8s",
            "get_events",
            "Look for OOMKilled / BackOff events",
            {"namespace": "default"},
        ),
        DiagnosticStep(
            3,
            "k8s",
            "describe_deployment",
            "Inspect memory requests/limits on the Deployment",
            {"namespace": "default", "name": "api"},
        ),
        DiagnosticStep(
            4,
            "k8s",
            "get_logs",
            "Capture pre-OOM application logs if still available",
            {"namespace": "default", "name": "api-7d9f", "tail_lines": 100},
        ),
    ),
    gated_writes=(
        GatedWriteAction(
            "k8s",
            "scale_deployment",
            "Temporarily scale out to absorb load while limits are reviewed",
            {"namespace": "default", "name": "api", "replicas": 3},
            note="HITL required; scaling does not fix undersized memory limits",
        ),
        GatedWriteAction(
            "k8s",
            "restart_deployment",
            "Restart after memory limit / leak fix is applied",
            {"namespace": "default", "name": "api"},
            note="HITL required",
        ),
    ),
    rollback_refs=(
        RollbackRef(
            "rb-oom-restore-limits",
            "Restore previous memory request/limit if a limit bump caused side effects",
            command_hint=(
                "kubectl set resources deployment/<name> "
                "-c <container> --limits=memory=<prior> --requests=memory=<prior> -n <ns>"
            ),
            related_action="scale_deployment",
        ),
        RollbackRef(
            "rb-oom-scale-back",
            "Scale replicas back to prior steady-state after pressure eases",
            command_hint="kubectl scale deployment/<name> --replicas=<prior> -n <ns>",
            related_action="scale_deployment",
        ),
    ),
    operator_steps=(
        "Confirm OOMKilled via get_pods LastState / restart reason",
        "Cross-check get_events and describe_deployment memory limits",
        "Decide: leak fix vs raise limits vs temporary scale-out",
        "Request HITL before scale_deployment or restart_deployment",
        "After change, verify pods stay Running; else apply rb-oom-restore-limits",
        "Escalate with memory evidence if OOM persists under raised limits",
    ),
)

DISK_PRESSURE_RUNBOOK = Runbook(
    id="k8s-disk-pressure",
    fault_type="DiskPressure",
    title="Node / ephemeral disk pressure triage",
    summary=(
        "Identify DiskPressure nodes and affected pods; prefer read diagnostics "
        "and gated pod eviction/restart; rollback by restoring capacity or prior scale."
    ),
    diagnostic_reads=(
        DiagnosticStep(
            1,
            "k8s",
            "get_nodes",
            "Find nodes with DiskPressure / ephemeral-storage pressure conditions",
            {},
        ),
        DiagnosticStep(
            2,
            "k8s",
            "get_pods",
            "List pods Evicted or Pending due to disk / ephemeral-storage",
            {"namespace": "default"},
        ),
        DiagnosticStep(
            3,
            "k8s",
            "get_events",
            "Collect Evicted / FailedScheduling / disk pressure events",
            {"namespace": "default"},
        ),
        DiagnosticStep(
            4,
            "k8s",
            "get_deployments",
            "Map impacted Deployments for capacity decisions",
            {"namespace": "default"},
        ),
    ),
    gated_writes=(
        GatedWriteAction(
            "k8s",
            "delete_pod",
            "Evict a disk-bloated pod after confirming node pressure",
            {"namespace": "default", "name": "api-7d9f"},
            note="HITL required; prefer node drain/cleanup runbooks for persistent pressure",
        ),
        GatedWriteAction(
            "k8s",
            "scale_deployment",
            "Scale down noisy writers temporarily to relieve ephemeral disk",
            {"namespace": "default", "name": "api", "replicas": 1},
            note="HITL required",
        ),
    ),
    rollback_refs=(
        RollbackRef(
            "rb-disk-restore-replicas",
            "Restore Deployment replica count after disk pressure clears",
            command_hint="kubectl scale deployment/<name> --replicas=<prior> -n <ns>",
            related_action="scale_deployment",
        ),
        RollbackRef(
            "rb-disk-uncordon",
            "Uncordon nodes that were cordoned during emergency disk cleanup",
            command_hint="kubectl uncordon <node>",
            related_action=None,
        ),
    ),
    operator_steps=(
        "Identify DiskPressure nodes via get_nodes",
        "Correlate Evicted/Pending pods and Warning events",
        "Free ephemeral disk (logs/images) or gate delete_pod / scale_deployment via HITL",
        "After relief, apply rb-disk-restore-replicas and rb-disk-uncordon as needed",
        "Escalate to platform if pressure returns within the MTTR window",
    ),
)

DEPLOYMENT_ROLLBACK_RUNBOOK = Runbook(
    id="k8s-deployment-rollback",
    fault_type="DeploymentRollback",
    title="Bad Deployment rollout rollback",
    summary=(
        "Confirm unhealthy rollout, gather describe/events evidence, "
        "then gate restart/scale while referencing kubectl rollout undo as primary rollback."
    ),
    diagnostic_reads=(
        DiagnosticStep(
            1,
            "k8s",
            "describe_deployment",
            "Inspect available/unavailable replicas and revision",
            {"namespace": "default", "name": "api"},
        ),
        DiagnosticStep(
            2,
            "k8s",
            "get_pods",
            "See new ReplicaSet pods failing readiness/startup",
            {"namespace": "default"},
        ),
        DiagnosticStep(
            3,
            "k8s",
            "get_events",
            "Capture FailedCreate / ProgressDeadlineExceeded / probe failures",
            {"namespace": "default"},
        ),
        DiagnosticStep(
            4,
            "k8s",
            "get_deployments",
            "Compare replica readiness across Deployments in the namespace",
            {"namespace": "default"},
        ),
    ),
    gated_writes=(
        GatedWriteAction(
            "k8s",
            "restart_deployment",
            "Only if undo is unavailable and a safe restart is approved",
            {"namespace": "default", "name": "api"},
            note="HITL required; prefer rollout undo (rollback ref) over restart",
        ),
        GatedWriteAction(
            "k8s",
            "scale_deployment",
            "Pause blast radius by scaling the bad revision down if undo blocked",
            {"namespace": "default", "name": "api", "replicas": 1},
            note="HITL required; temporary containment only",
        ),
    ),
    rollback_refs=(
        RollbackRef(
            "rb-deploy-rollout-undo",
            "Primary rollback: undo to previous Deployment revision",
            command_hint="kubectl rollout undo deployment/<name> -n <ns>",
            related_action="restart_deployment",
        ),
        RollbackRef(
            "rb-deploy-rollout-undo-to-revision",
            "Undo to a specific known-good revision when history is intact",
            command_hint="kubectl rollout undo deployment/<name> --to-revision=<n> -n <ns>",
            related_action="restart_deployment",
        ),
        RollbackRef(
            "rb-deploy-restore-replicas",
            "Restore replica count after emergency scale-down containment",
            command_hint="kubectl scale deployment/<name> --replicas=<prior> -n <ns>",
            related_action="scale_deployment",
        ),
    ),
    operator_steps=(
        "Describe Deployment and confirm ProgressDeadlineExceeded / unavailable replicas",
        "Gather failing pod + event evidence for the change ticket",
        "Primary remediation: apply rb-deploy-rollout-undo (operator / gated change)",
        "If undo blocked, request HITL for scale_deployment containment",
        "Verify rollout status healthy; restore replicas via rb-deploy-restore-replicas",
        "Escalate if undo history is missing or cluster API rejects the rollback",
    ),
)

IAM_PERMISSION_RUNBOOK = Runbook(
    id="cloud-iam-permission-denied",
    fault_type="IAMPermissionDenied",
    title="IAM / permission denied triage",
    summary=(
        "Treat AccessDenied/Forbidden as identity/policy issues: "
        "read-only inventory first, no privilege-escalating writes without HITL, "
        "rollback by reverting the last role/policy change."
    ),
    diagnostic_reads=(
        DiagnosticStep(
            1,
            "aws",
            "describe_instances",
            "Confirm the caller can still inventory compute (scope of denial)",
            {},
        ),
        DiagnosticStep(
            2,
            "aws",
            "list_eks_clusters",
            "Check whether cluster list is also denied (broad IAM outage vs single action)",
            {},
        ),
        DiagnosticStep(
            3,
            "k8s",
            "list_namespaces",
            "Probe RBAC: can the kube identity list namespaces?",
            {},
        ),
        DiagnosticStep(
            4,
            "k8s",
            "get_pods",
            "Probe RBAC on namespaced reads if namespace list succeeds",
            {"namespace": "default"},
        ),
    ),
    gated_writes=(
        GatedWriteAction(
            "k8s",
            "restart_deployment",
            "Do not use restart to 'fix' permission errors; only if a stuck rollout "
            "remains after IAM is restored",
            {"namespace": "default", "name": "api"},
            note="HITL required; IAM fix is out-of-band (policy/role), not this write",
        ),
    ),
    rollback_refs=(
        RollbackRef(
            "rb-iam-revert-policy",
            "Revert the last IAM policy / role binding change that introduced the denial",
            command_hint=(
                "aws iam get-policy-version / set-default-policy-version "
                "OR kubectl delete rolebinding <bad-binding> -n <ns>"
            ),
            related_action=None,
        ),
        RollbackRef(
            "rb-iam-restore-sa-annotation",
            "Restore prior IRSA / Workload Identity service-account annotation if mutated",
            command_hint="kubectl annotate sa <name> eks.amazonaws.com/role-arn=<prior> -n <ns> --overwrite",
            related_action=None,
        ),
    ),
    operator_steps=(
        "Capture the exact AccessDenied / Forbidden / 403 message and principal",
        "Run read diagnostics (AWS inventory + K8s RBAC probes) to bound the blast radius",
        "Fix identity/policy out-of-band; do not escalate privileges from the agent",
        "Apply rb-iam-revert-policy if a recent change caused the denial",
        "Only after IAM is restored, consider HITL-gated restart_deployment for stuck apps",
        "Escalate to security/IAM owners if the principal should not have had access",
    ),
)

_CATALOG: tuple[Runbook, ...] = (
    CRASHLOOP_RUNBOOK,
    OOM_RUNBOOK,
    DISK_PRESSURE_RUNBOOK,
    DEPLOYMENT_ROLLBACK_RUNBOOK,
    IAM_PERMISSION_RUNBOOK,
)

RUNBOOKS_BY_ID: dict[str, Runbook] = {rb.id: rb for rb in _CATALOG}
RUNBOOKS_BY_FAULT: dict[str, Runbook] = {rb.fault_type: rb for rb in _CATALOG}

GENERIC_SOP_STEPS: tuple[str, ...] = (
    "Acknowledge the alert in the on-call channel",
    "Inspect dashboards / logs for the affected service",
    "Apply the documented runbook; escalate if MTTR budget is exceeded",
)


def all_runbooks() -> tuple[Runbook, ...]:
    return _CATALOG


def get_runbook(runbook_id: str) -> Runbook | None:
    return RUNBOOKS_BY_ID.get(runbook_id)


def generic_sop_dict(*, reason: str | None = None) -> dict[str, Any]:
    """Legacy three-liner fallback when no typed fault matches."""
    return {
        "title": "Manual SOP fallback",
        "runbook_id": GENERIC_RUNBOOK_ID,
        "fault_type": GENERIC_FAULT_TYPE,
        "summary": "Generic degrade path when fault type is unrecognized",
        "steps": list(GENERIC_SOP_STEPS),
        "diagnostic_reads": [],
        "gated_writes": [],
        "rollback_refs": [],
        "reason": reason,
    }
