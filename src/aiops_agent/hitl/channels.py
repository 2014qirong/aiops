"""HITL notification channels: callback, webhook, Slack, file."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable, Protocol

from aiops_agent.hitl.models import ApprovalRequest
from aiops_agent.hitl.store import ApprovalStore


class HitlChannel(Protocol):
    """Notify humans that an approval is pending. Decisions land in the store."""

    name: str

    def notify(self, request: ApprovalRequest) -> dict[str, Any]:
        """Send approval card / webhook. Return metadata for evidence."""


class CallbackChannel:
    """Legacy sync callback — decides immediately (eval / CLI approve|deny)."""

    name = "callback"

    def __init__(self, callback: Callable[[dict[str, Any]], bool] | None) -> None:
        self._callback = callback

    def notify(self, request: ApprovalRequest) -> dict[str, Any]:
        approved = False
        if callable(self._callback):
            approved = bool(
                self._callback(
                    {
                        "provider": request.provider,
                        "action": request.action,
                        "params": request.params,
                        "risk_reason": request.risk_reason,
                        "approval_id": request.approval_id,
                        "run_id": request.run_id,
                    }
                )
            )
        return {
            "channel": self.name,
            "immediate": True,
            "approved": approved,
            "approver": "callback",
        }


class FileChannel:
    """Persist pending request; humans decide via CLI / HTTP decide endpoint."""

    name = "file"

    def __init__(self, store: ApprovalStore) -> None:
        self._store = store

    def notify(self, request: ApprovalRequest) -> dict[str, Any]:
        self._store.put(request)
        return {
            "channel": self.name,
            "approval_id": request.approval_id,
            "hint": (
                f"aiops --hitl-decide {request.approval_id} approve "
                f"| aiops --hitl-decide {request.approval_id} deny"
            ),
        }


class WebhookChannel:
    """POST approval payload to an external webhook; poll store for decision."""

    name = "webhook"

    def __init__(
        self,
        store: ApprovalStore,
        *,
        url: str | None = None,
        timeout_sec: float = 10.0,
    ) -> None:
        self._store = store
        self._url = (url or os.environ.get("AIOPS_HITL_WEBHOOK_URL") or "").strip()
        self._timeout = timeout_sec

    def notify(self, request: ApprovalRequest) -> dict[str, Any]:
        self._store.put(request)
        meta: dict[str, Any] = {
            "channel": self.name,
            "approval_id": request.approval_id,
            "webhook_configured": bool(self._url),
        }
        if not self._url:
            meta["error"] = "AIOPS_HITL_WEBHOOK_URL unset; waiting on store only"
            return meta
        body = json.dumps(
            {
                "event": "aiops.hitl.approval_requested",
                "approval": request.to_dict(),
                "actions": {
                    "approve": {"approval_id": request.approval_id, "decision": "approve"},
                    "deny": {"approval_id": request.approval_id, "decision": "deny"},
                },
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            self._url,
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": "aiops-hitl/0.1"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                meta["http_status"] = getattr(resp, "status", None) or resp.getcode()
        except urllib.error.HTTPError as exc:
            meta["http_status"] = exc.code
            meta["error"] = f"webhook HTTP {exc.code}"
        except Exception as exc:  # noqa: BLE001 — channel must not crash the graph
            meta["error"] = f"{type(exc).__name__}: {exc}"
        return meta


class SlackChannel:
    """Post a Block Kit approval card via Slack Web API (chat.postMessage).

    Interactive buttons need a public decide endpoint (``AIOPS_HITL_CALLBACK_URL``)
    or operators can use ``aiops --hitl-decide``. Never logs bot tokens.
    """

    name = "slack"

    def __init__(
        self,
        store: ApprovalStore,
        *,
        token: str | None = None,
        channel: str | None = None,
        callback_url: str | None = None,
        timeout_sec: float = 10.0,
    ) -> None:
        self._store = store
        self._token = (token or os.environ.get("SLACK_BOT_TOKEN") or "").strip()
        self._channel = (
            channel
            or os.environ.get("SLACK_HITL_CHANNEL")
            or os.environ.get("AIOPS_HITL_SLACK_CHANNEL")
            or ""
        ).strip()
        self._callback_url = (
            callback_url or os.environ.get("AIOPS_HITL_CALLBACK_URL") or ""
        ).strip()
        self._timeout = timeout_sec

    def _blocks(self, request: ApprovalRequest) -> list[dict[str, Any]]:
        title = f"AIOps HITL · {request.provider or '?'}:{request.action or '?'}"
        params_preview = json.dumps(request.params or {}, ensure_ascii=False)[:500]
        text = (
            f"*High-risk write needs approval*\n"
            f"• Provider: `{request.provider}`\n"
            f"• Action: `{request.action}`\n"
            f"• Reason: {request.risk_reason or 'n/a'}\n"
            f"• Approval ID: `{request.approval_id}`\n"
            f"• Params: `{params_preview}`"
        )
        blocks: list[dict[str, Any]] = [
            {"type": "header", "text": {"type": "plain_text", "text": title[:150]}},
            {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        ]
        if self._callback_url:
            blocks.append(
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "Approve"},
                            "style": "primary",
                            "action_id": "aiops_hitl_approve",
                            "value": request.approval_id,
                        },
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "Deny"},
                            "style": "danger",
                            "action_id": "aiops_hitl_deny",
                            "value": request.approval_id,
                        },
                    ],
                }
            )
        else:
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": (
                            f"Decide via CLI:\n"
                            f"`aiops --hitl-decide {request.approval_id} approve`\n"
                            f"`aiops --hitl-decide {request.approval_id} deny`"
                        ),
                    },
                }
            )
        return blocks

    def notify(self, request: ApprovalRequest) -> dict[str, Any]:
        self._store.put(request)
        meta: dict[str, Any] = {
            "channel": self.name,
            "approval_id": request.approval_id,
            "slack_channel": self._channel or None,
            "token_configured": bool(self._token),
        }
        if not self._token or not self._channel:
            meta["error"] = "SLACK_BOT_TOKEN / SLACK_HITL_CHANNEL unset; waiting on store"
            return meta
        payload = {
            "channel": self._channel,
            "text": f"AIOps HITL approval required: {request.provider}:{request.action}",
            "blocks": self._blocks(request),
        }
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            "https://slack.com/api/chat.postMessage",
            data=body,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Authorization": f"Bearer {self._token}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                raw = resp.read().decode("utf-8")
            data = json.loads(raw) if raw else {}
            meta["ok"] = bool(data.get("ok"))
            meta["ts"] = data.get("ts")
            if not data.get("ok"):
                # Do not echo token; Slack error string is safe.
                meta["error"] = str(data.get("error") or "slack_api_error")
        except Exception as exc:  # noqa: BLE001
            meta["error"] = f"{type(exc).__name__}: {exc}"
        return meta


def build_channel(
    kind: str | None,
    *,
    store: ApprovalStore,
    callback: Callable[[dict[str, Any]], bool] | None = None,
) -> HitlChannel:
    """Factory from CLI / env name."""
    name = (kind or os.environ.get("AIOPS_HITL_CHANNEL") or "callback").strip().lower()
    if name in ("callback", "approve", "deny", "none"):
        return CallbackChannel(callback)
    if name == "file":
        return FileChannel(store)
    if name == "webhook":
        return WebhookChannel(store)
    if name == "slack":
        return SlackChannel(store)
    raise ValueError(f"unknown HITL channel: {kind!r}")
