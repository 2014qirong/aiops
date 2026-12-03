"""Fault-type detection and runbook binding for the fallback path."""

from __future__ import annotations

import re
from typing import Any, Mapping

from aiops_agent.runbooks.catalog import (
    GENERIC_FAULT_TYPE,
    GENERIC_RUNBOOK_ID,
    RUNBOOKS_BY_FAULT,
    all_runbooks,
    generic_sop_dict,
)
from aiops_agent.runbooks.models import Runbook

# Ordered matchers: first hit wins. Patterns are searched against lowercased text.
_FAULT_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "CrashLoopBackOff",
        (
            "crashloopbackoff",
            "crashloop",
            "crash loop",
            "crash-loop",
            "back-off restarting",
            "backoff restarting",
        ),
    ),
    (
        "OOMKilled",
        (
            "oomkilled",
            "oom killed",
            "oom-killed",
            "out of memory",
            "outofmemory",
            "exit code 137",
            "reason: oom",
        ),
    ),
    (
        "DiskPressure",
        (
            "diskpressure",
            "disk pressure",
            "disk-pressure",
            "ephemeral-storage",
            "ephemeral storage",
            "no space left",
            "disk full",
            "inode",
        ),
    ),
    (
        "DeploymentRollback",
        (
            "rollout undo",
            "rollback deployment",
            "deployment rollback",
            "bad deploy",
            "bad rollout",
            "failed rollout",
            "progressdeadlineexceeded",
            "rollout failed",
            "undo deployment",
        ),
    ),
    (
        "IAMPermissionDenied",
        (
            "permission denied",
            "accessdenied",
            "access denied",
            "not authorized",
            "unauthorized",
            "forbidden",
            "access is denied",
            "iam policy",
            "rbac",
            "403",
            "status: 403",
            "(403)",
        ),
    ),
)


def _collect_text(state: Mapping[str, Any] | None, extra: str | None = None) -> str:
    """Concatenate operator-visible and error signals for fault matching."""
    parts: list[str] = []
    if extra:
        parts.append(extra)
    if not state:
        return " ".join(parts)

    for key in (
        "raw_input",
        "sanitized_input",
        "error_context",
        "risk_reason",
        "observer_notes",
        "block_reason",
    ):
        val = state.get(key)
        if val:
            parts.append(str(val))

    plan = state.get("plan") or {}
    if isinstance(plan, dict):
        rationale = plan.get("rationale")
        if rationale:
            parts.append(str(rationale))

    result = state.get("execution_result") or {}
    if isinstance(result, dict):
        err = result.get("error")
        if err:
            parts.append(str(err))
        data = result.get("data")
        if data is not None:
            parts.append(str(data))

    return " ".join(parts)


def detect_fault_type(text: str) -> str | None:
    """Return catalog fault_type for text, or None if unrecognized."""
    if not text:
        return None
    # Normalize separators so "CrashLoopBackOff" / "crash_loop" still match.
    lower = text.lower()
    compact = re.sub(r"[\s_]+", "", lower)
    haystacks = (lower, compact)
    for fault_type, patterns in _FAULT_PATTERNS:
        for pat in patterns:
            needle = pat.lower()
            needle_compact = re.sub(r"[\s_]+", "", needle)
            if any(needle in h or needle_compact in h for h in haystacks):
                return fault_type
    return None


def detect_fault_type_from_state(state: Mapping[str, Any] | None) -> str | None:
    return detect_fault_type(_collect_text(state))


def resolve_runbook(
    state: Mapping[str, Any] | None = None,
    *,
    text: str | None = None,
) -> Runbook | None:
    """Pick a typed runbook from state/text; None → caller should use generic SOP."""
    combined = _collect_text(state, extra=text)
    fault = detect_fault_type(combined)
    if fault is None:
        return None
    return RUNBOOKS_BY_FAULT.get(fault)


def build_fallback_sop(
    state: Mapping[str, Any] | None = None,
    *,
    reason: str | None = None,
) -> dict[str, Any]:
    """Bind fallback payload: typed runbook SOP or generic three-liner."""
    effective_reason = reason
    if state and not effective_reason:
        effective_reason = (
            state.get("risk_reason") or state.get("block_reason") or "circuit break"
        )
    runbook = resolve_runbook(state)
    if runbook is None:
        return generic_sop_dict(reason=effective_reason)
    return runbook.to_sop_dict(reason=effective_reason)


def is_generic_sop(sop: Mapping[str, Any] | None) -> bool:
    if not sop:
        return True
    return sop.get("runbook_id") == GENERIC_RUNBOOK_ID or sop.get("fault_type") == GENERIC_FAULT_TYPE


def catalog_fault_types() -> tuple[str, ...]:
    return tuple(rb.fault_type for rb in all_runbooks())
