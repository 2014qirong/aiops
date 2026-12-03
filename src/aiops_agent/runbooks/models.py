"""Typed accident runbook models (diagnostic reads, gated writes, rollback refs)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class DiagnosticStep:
    """Ordered read-only diagnostic action (auto-executable under risk gate)."""

    order: int
    provider: str
    action: str
    purpose: str
    params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class GatedWriteAction:
    """Mutating remediation that must pass HITL before execute."""

    provider: str
    action: str
    purpose: str
    params: dict[str, Any] = field(default_factory=dict)
    requires_hitl: bool = True
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RollbackRef:
    """Reference to a rollback procedure (adapter action and/or operator command)."""

    ref_id: str
    description: str
    command_hint: str | None = None
    related_action: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Runbook:
    """Structured SOP bound to a fault type for fallback / circuit-break."""

    id: str
    fault_type: str
    title: str
    summary: str
    diagnostic_reads: tuple[DiagnosticStep, ...]
    gated_writes: tuple[GatedWriteAction, ...]
    rollback_refs: tuple[RollbackRef, ...]
    operator_steps: tuple[str, ...]

    def to_sop_dict(self, *, reason: str | None = None) -> dict[str, Any]:
        """Serialize for evidence / execution_result.sop payload."""
        return {
            "title": self.title,
            "runbook_id": self.id,
            "fault_type": self.fault_type,
            "summary": self.summary,
            "steps": list(self.operator_steps),
            "diagnostic_reads": [s.to_dict() for s in self.diagnostic_reads],
            "gated_writes": [w.to_dict() for w in self.gated_writes],
            "rollback_refs": [r.to_dict() for r in self.rollback_refs],
            "reason": reason,
        }
