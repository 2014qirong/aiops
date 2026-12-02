"""HITL approval request / decision models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4


DecisionStatus = Literal["pending", "approved", "denied", "timeout"]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class ApprovalRequest:
    """A high-risk write awaiting human approval."""

    provider: str | None
    action: str | None
    params: dict[str, Any] = field(default_factory=dict)
    risk_reason: str | None = None
    prompt_preview: str | None = None
    run_id: str | None = None
    approval_id: str = field(default_factory=lambda: uuid4().hex)
    channel: str = "callback"
    created_at: str = field(default_factory=_utc_now_iso)
    status: DecisionStatus = "pending"
    decided_at: str | None = None
    approver: str | None = None
    decision_note: str | None = None
    notify_meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ApprovalRequest:
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        payload = {k: v for k, v in data.items() if k in known}
        payload.setdefault("params", {})
        payload.setdefault("notify_meta", {})
        return cls(**payload)


@dataclass
class ApprovalDecision:
    """Outcome of an approval wait (approve / deny / timeout)."""

    approval_id: str
    approved: bool
    status: DecisionStatus
    channel: str
    approver: str | None = None
    reason: str | None = None
    decided_at: str | None = None
    request: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
