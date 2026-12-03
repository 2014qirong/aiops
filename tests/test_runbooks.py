"""Accident runbook pack — typed SOP dispatch for P0 fault types."""

from __future__ import annotations

import pytest

from aiops_agent.adapters.aws import force_aws_stub_mode
from aiops_agent.adapters.k8s import force_k8s_stub_mode
from aiops_agent.adapters.tencent import force_tencent_stub_mode
from aiops_agent.graph.graph import run_agent
from aiops_agent.graph.nodes import fallback_node
from aiops_agent.runbooks import (
    GENERIC_RUNBOOK_ID,
    all_runbooks,
    build_fallback_sop,
    catalog_fault_types,
    detect_fault_type,
    is_generic_sop,
    resolve_runbook,
)


REQUIRED_FAULTS = {
    "CrashLoopBackOff",
    "OOMKilled",
    "DiskPressure",
    "DeploymentRollback",
    "IAMPermissionDenied",
}


def test_catalog_covers_p0_fault_types():
    faults = set(catalog_fault_types())
    assert REQUIRED_FAULTS <= faults
    for rb in all_runbooks():
        assert rb.diagnostic_reads, f"{rb.id} missing diagnostic reads"
        assert rb.gated_writes, f"{rb.id} missing gated writes"
        assert all(w.requires_hitl for w in rb.gated_writes)
        assert rb.rollback_refs, f"{rb.id} missing rollback refs"
        assert rb.operator_steps


@pytest.mark.parametrize(
    "text,fault",
    [
        ("Pods stuck in CrashLoopBackOff in namespace prod", "CrashLoopBackOff"),
        ("container was OOMKilled exit code 137", "OOMKilled"),
        ("node has DiskPressure ephemeral-storage full", "DiskPressure"),
        ("bad deploy — need deployment rollback / rollout undo", "DeploymentRollback"),
        ("AccessDenied: User is not authorized to perform iam:PassRole", "IAMPermissionDenied"),
        ("kubectl get pods returns Forbidden RBAC 403", "IAMPermissionDenied"),
    ],
)
def test_detect_fault_type(text, fault):
    assert detect_fault_type(text) == fault


def test_unknown_text_stays_generic():
    assert detect_fault_type("list pods in default please") is None
    sop = build_fallback_sop({"raw_input": "list pods in default please"}, reason="circuit break")
    assert is_generic_sop(sop)
    assert sop["runbook_id"] == GENERIC_RUNBOOK_ID
    assert sop["steps"] == [
        "Acknowledge the alert in the on-call channel",
        "Inspect dashboards / logs for the affected service",
        "Apply the documented runbook; escalate if MTTR budget is exceeded",
    ]


@pytest.mark.parametrize(
    "prompt,fault,runbook_id",
    [
        (
            "Pods in CrashLoopBackOff for deployment api — restart the api deployment",
            "CrashLoopBackOff",
            "k8s-crashloop-backoff",
        ),
        (
            "api pods OOMKilled out of memory — scale the api deployment",
            "OOMKilled",
            "k8s-oomkilled",
        ),
        (
            "DiskPressure on nodes — scale the api deployment down",
            "DiskPressure",
            "k8s-disk-pressure",
        ),
        (
            "Failed rollout ProgressDeadlineExceeded — rollback deployment api restart",
            "DeploymentRollback",
            "k8s-deployment-rollback",
        ),
        (
            "Permission denied Forbidden 403 on restart — restart the api deployment",
            "IAMPermissionDenied",
            "cloud-iam-permission-denied",
        ),
    ],
)
def test_fallback_dispatch_binds_typed_runbook(prompt, fault, runbook_id):
    """Generic three-liner must NOT be the only path for P0 fault types."""
    with force_k8s_stub_mode(), force_aws_stub_mode(), force_tencent_stub_mode():
        result = run_agent(prompt)  # no HITL callback → deny → fallback

    assert result["is_fallback"] is True
    sop = (result.get("execution_result") or {}).get("sop") or {}
    assert sop, "fallback should emit an SOP payload"
    assert not is_generic_sop(sop), f"expected typed runbook for {fault}, got generic: {sop}"
    assert sop["fault_type"] == fault
    assert sop["runbook_id"] == runbook_id
    assert len(sop["diagnostic_reads"]) >= 1
    assert all(w.get("requires_hitl") is True for w in sop["gated_writes"])
    assert len(sop["rollback_refs"]) >= 1
    assert runbook_id in (result.get("conclusion") or "")
    fallback_evidence = [
        e for e in result["evidence"] if e.get("step") == "fallback"
    ]
    assert fallback_evidence
    assert fallback_evidence[-1]["detail"].get("runbook_id") == runbook_id


def test_fallback_node_direct_uses_state_signals():
    state = {
        "raw_input": "investigate service health",
        "error_context": "pod terminated OOMKilled",
        "risk_reason": "HITL denied or no approver configured",
        "evidence": [],
    }
    out = fallback_node(state)
    sop = out["execution_result"]["sop"]
    assert sop["fault_type"] == "OOMKilled"
    assert sop["runbook_id"] == "k8s-oomkilled"
    assert not is_generic_sop(sop)


def test_resolve_runbook_prefers_crashloop_over_generic_restart_wording():
    rb = resolve_runbook({"raw_input": "CrashLoopBackOff on api; consider restart"})
    assert rb is not None
    assert rb.fault_type == "CrashLoopBackOff"


def test_unrelated_hitl_deny_still_allows_generic():
    """Without fault keywords, legacy generic SOP remains available."""
    with force_k8s_stub_mode(), force_aws_stub_mode(), force_tencent_stub_mode():
        result = run_agent("Restart the api deployment in default namespace")
    assert result["is_fallback"] is True
    sop = (result.get("execution_result") or {}).get("sop") or {}
    assert is_generic_sop(sop)
    assert sop["runbook_id"] == GENERIC_RUNBOOK_ID
