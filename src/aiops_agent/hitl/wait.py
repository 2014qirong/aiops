"""Wait / poll for an approval decision (same run resume)."""

from __future__ import annotations

import os
import time
from typing import Any, Callable

from aiops_agent.hitl.channels import CallbackChannel, HitlChannel
from aiops_agent.hitl.models import ApprovalDecision, ApprovalRequest
from aiops_agent.hitl.store import ApprovalStore


def _default_timeout() -> float:
    raw = (os.environ.get("AIOPS_HITL_TIMEOUT") or "300").strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 300.0


def _default_poll() -> float:
    raw = (os.environ.get("AIOPS_HITL_POLL_INTERVAL") or "0.5").strip()
    try:
        return max(0.05, float(raw))
    except ValueError:
        return 0.5


def request_and_wait(
    *,
    channel: HitlChannel,
    store: ApprovalStore,
    provider: str | None,
    action: str | None,
    params: dict[str, Any] | None = None,
    risk_reason: str | None = None,
    prompt_preview: str | None = None,
    run_id: str | None = None,
    timeout_sec: float | None = None,
    poll_interval_sec: float | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> ApprovalDecision:
    """Notify via channel, then wait until decided or timeout.

    For ``CallbackChannel``, the decision is immediate (no poll).
    Otherwise the same ``run_agent`` invoke blocks until store updates
    (CLI decide / webhook / Slack) or timeout → deny + status=timeout.
    """
    timeout = _default_timeout() if timeout_sec is None else max(0.0, timeout_sec)
    poll = _default_poll() if poll_interval_sec is None else max(0.05, poll_interval_sec)

    request = ApprovalRequest(
        provider=provider,
        action=action,
        params=dict(params or {}),
        risk_reason=risk_reason,
        prompt_preview=prompt_preview,
        run_id=run_id,
        channel=getattr(channel, "name", "unknown"),
    )
    store.put(request)
    notify_meta = channel.notify(request) or {}
    request.notify_meta = dict(notify_meta)
    store.put(request)

    # Immediate callback path (eval / --hitl approve|deny)
    if isinstance(channel, CallbackChannel) or notify_meta.get("immediate"):
        approved = bool(notify_meta.get("approved"))
        status = "approved" if approved else "denied"
        decided = store.decide(
            request.approval_id,
            status=status,  # type: ignore[arg-type]
            approver=str(notify_meta.get("approver") or "callback"),
            note="immediate callback",
        )
        final = decided or store.get(request.approval_id) or request
        return ApprovalDecision(
            approval_id=final.approval_id,
            approved=approved,
            status=final.status,
            channel=final.channel,
            approver=final.approver,
            reason=final.decision_note or risk_reason,
            decided_at=final.decided_at,
            request=final.to_dict(),
        )

    deadline = clock() + timeout
    while clock() < deadline:
        current = store.get(request.approval_id)
        if current and current.status in ("approved", "denied"):
            return ApprovalDecision(
                approval_id=current.approval_id,
                approved=current.status == "approved",
                status=current.status,
                channel=current.channel,
                approver=current.approver,
                reason=current.decision_note,
                decided_at=current.decided_at,
                request=current.to_dict(),
            )
        remaining = deadline - clock()
        sleeper(min(poll, max(remaining, 0.0)))

    timed = store.decide(
        request.approval_id,
        status="timeout",
        approver=None,
        note=f"timed out after {timeout:g}s",
    )
    final = timed or store.get(request.approval_id) or request
    return ApprovalDecision(
        approval_id=final.approval_id,
        approved=False,
        status="timeout",
        channel=final.channel,
        approver=None,
        reason=final.decision_note or f"HITL timed out after {timeout:g}s",
        decided_at=final.decided_at,
        request=final.to_dict(),
    )
