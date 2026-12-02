"""Approval store — memory + file backends for cross-process decide/resume."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Protocol

from aiops_agent.hitl.models import ApprovalRequest, DecisionStatus, _utc_now_iso


class ApprovalStore(Protocol):
    def put(self, request: ApprovalRequest) -> ApprovalRequest: ...

    def get(self, approval_id: str) -> ApprovalRequest | None: ...

    def decide(
        self,
        approval_id: str,
        *,
        status: DecisionStatus,
        approver: str | None = None,
        note: str | None = None,
    ) -> ApprovalRequest | None: ...


class MemoryApprovalStore:
    """Process-local store (tests / single-process Slack wait)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._items: dict[str, ApprovalRequest] = {}

    def put(self, request: ApprovalRequest) -> ApprovalRequest:
        with self._lock:
            self._items[request.approval_id] = request
            return request

    def get(self, approval_id: str) -> ApprovalRequest | None:
        with self._lock:
            item = self._items.get(approval_id)
            return ApprovalRequest.from_dict(item.to_dict()) if item else None

    def decide(
        self,
        approval_id: str,
        *,
        status: DecisionStatus,
        approver: str | None = None,
        note: str | None = None,
    ) -> ApprovalRequest | None:
        with self._lock:
            item = self._items.get(approval_id)
            if item is None:
                return None
            if item.status != "pending":
                return ApprovalRequest.from_dict(item.to_dict())
            item.status = status
            item.approver = approver
            item.decision_note = note
            item.decided_at = _utc_now_iso()
            return ApprovalRequest.from_dict(item.to_dict())


class FileApprovalStore:
    """Directory of JSON files — CLI decide can unblock another process waiting."""

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(
            root
            or os.environ.get("AIOPS_HITL_STORE_DIR")
            or (Path.cwd() / ".aiops-hitl")
        )
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _path(self, approval_id: str) -> Path:
        safe = "".join(c for c in approval_id if c.isalnum() or c in "-_")
        return self.root / f"{safe}.json"

    def put(self, request: ApprovalRequest) -> ApprovalRequest:
        with self._lock:
            path = self._path(request.approval_id)
            path.write_text(
                json.dumps(request.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            return request

    def get(self, approval_id: str) -> ApprovalRequest | None:
        with self._lock:
            path = self._path(approval_id)
            if not path.exists():
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            return ApprovalRequest.from_dict(data)

    def decide(
        self,
        approval_id: str,
        *,
        status: DecisionStatus,
        approver: str | None = None,
        note: str | None = None,
    ) -> ApprovalRequest | None:
        with self._lock:
            item = self.get(approval_id)
            if item is None:
                return None
            if item.status != "pending":
                return item
            item.status = status
            item.approver = approver
            item.decision_note = note
            item.decided_at = _utc_now_iso()
            self.put(item)
            return item


_DEFAULT_MEMORY = MemoryApprovalStore()


def default_store(*, prefer_file: bool = False) -> ApprovalStore:
    """Resolve store from env. File store when AIOPS_HITL_STORE_DIR set or prefer_file."""
    if prefer_file or os.environ.get("AIOPS_HITL_STORE_DIR"):
        return FileApprovalStore()
    return _DEFAULT_MEMORY
