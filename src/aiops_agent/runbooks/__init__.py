"""Accident runbook pack — typed SOPs bound into the fallback path."""

from aiops_agent.runbooks.catalog import (
    GENERIC_FAULT_TYPE,
    GENERIC_RUNBOOK_ID,
    all_runbooks,
    get_runbook,
)
from aiops_agent.runbooks.dispatch import (
    build_fallback_sop,
    catalog_fault_types,
    detect_fault_type,
    is_generic_sop,
    resolve_runbook,
)
from aiops_agent.runbooks.models import (
    DiagnosticStep,
    GatedWriteAction,
    RollbackRef,
    Runbook,
)

__all__ = [
    "DiagnosticStep",
    "GENERIC_FAULT_TYPE",
    "GENERIC_RUNBOOK_ID",
    "GatedWriteAction",
    "RollbackRef",
    "Runbook",
    "all_runbooks",
    "build_fallback_sop",
    "catalog_fault_types",
    "detect_fault_type",
    "get_runbook",
    "is_generic_sop",
    "resolve_runbook",
]
