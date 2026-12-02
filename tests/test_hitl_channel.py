"""HITL Slack / webhook / file channel + timeout / same-run resume."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from unittest.mock import patch

from aiops_agent.adapters.aws import force_aws_stub_mode
from aiops_agent.adapters.k8s import force_k8s_stub_mode
from aiops_agent.adapters.tencent import force_tencent_stub_mode
from aiops_agent.graph.graph import run_agent
from aiops_agent.hitl import (
    FileApprovalStore,
    FileChannel,
    MemoryApprovalStore,
    SlackChannel,
    WebhookChannel,
    request_and_wait,
)
from aiops_agent.hitl.server import _apply_decision


class _CaptureChannel:
    name = "file"

    def __init__(self, store: MemoryApprovalStore, box: dict) -> None:
        self._store = store
        self._box = box

    def notify(self, request):  # noqa: ANN001
        self._box["approval_id"] = request.approval_id
        self._store.put(request)
        return {"channel": "file", "approval_id": request.approval_id}


def test_file_channel_approve_resumes_same_run():
    store = MemoryApprovalStore()
    box: dict = {}
    channel = _CaptureChannel(store, box)
    result_holder: dict = {}

    def runner() -> None:
        with force_k8s_stub_mode(), force_aws_stub_mode(), force_tencent_stub_mode():
            result_holder["r"] = run_agent(
                "Restart the api deployment in default namespace",
                hitl_channel=channel,
                hitl_store=store,
                hitl_timeout_sec=5.0,
            )

    t = threading.Thread(target=runner)
    t.start()
    deadline = time.time() + 5
    while "approval_id" not in box and time.time() < deadline:
        time.sleep(0.05)
    assert "approval_id" in box
    store.decide(box["approval_id"], status="approved", approver="oncall@example", note="ok")
    t.join(timeout=6)
    result = result_holder["r"]
    assert result["hitl_approved"] is True
    assert result["hitl_status"] == "approved"
    assert result["hitl_approver"] == "oncall@example"
    assert result["hitl_approval_id"] == box["approval_id"]
    assert result["is_fallback"] is False
    assert result["execution_result"]["ok"] is True
    hitl_ev = next(e for e in result["evidence"] if e["step"] == "hitl")
    assert hitl_ev["detail"]["approver"] == "oncall@example"
    assert hitl_ev["detail"]["approval_id"] == box["approval_id"]


def test_file_channel_timeout_falls_back():
    store = MemoryApprovalStore()
    channel = FileChannel(store)
    with force_k8s_stub_mode(), force_aws_stub_mode(), force_tencent_stub_mode():
        result = run_agent(
            "Restart the api deployment in default namespace",
            hitl_channel=channel,
            hitl_store=store,
            hitl_timeout_sec=0.3,
        )
    assert result["hitl_approved"] is False
    assert result["hitl_status"] == "timeout"
    assert result["is_fallback"] is True
    assert "timed out" in (result.get("risk_reason") or "").lower()
    hitl_ev = next(e for e in result["evidence"] if e["step"] == "hitl")
    assert hitl_ev["detail"]["status"] == "timeout"


def test_webhook_channel_posts_payload(tmp_path: Path):
    store = FileApprovalStore(tmp_path)
    channel = WebhookChannel(store, url="https://example.test/hook")
    posted: dict = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def getcode(self):
            return 200

        status = 200

        def read(self):
            return b"{}"

    def fake_urlopen(req, timeout=0):  # noqa: ANN001
        posted["url"] = req.full_url
        posted["body"] = json.loads(req.data.decode("utf-8"))
        return _Resp()

    with patch("urllib.request.urlopen", fake_urlopen):
        decision = request_and_wait(
            channel=channel,
            store=store,
            provider="k8s",
            action="restart_deployment",
            params={"namespace": "default"},
            risk_reason="high-risk",
            timeout_sec=0.2,
            poll_interval_sec=0.05,
        )
    assert posted["url"] == "https://example.test/hook"
    assert posted["body"]["event"] == "aiops.hitl.approval_requested"
    assert posted["body"]["approval"]["action"] == "restart_deployment"
    assert decision.status == "timeout"
    assert decision.approved is False


def test_slack_channel_posts_block_kit(tmp_path: Path):
    store = FileApprovalStore(tmp_path)
    channel = SlackChannel(
        store,
        token="xoxb-test-token",
        channel="C012345",
        callback_url="https://example.test/slack/interactions",
    )

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"ok": True, "ts": "1.2"}).encode()

    captured: dict = {}

    def fake_urlopen(req, timeout=0):  # noqa: ANN001
        captured["auth"] = req.headers.get("Authorization")
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _Resp()

    with patch("urllib.request.urlopen", fake_urlopen):
        meta = channel.notify(
            __import__("aiops_agent.hitl.models", fromlist=["ApprovalRequest"]).ApprovalRequest(
                provider="k8s",
                action="delete_pod",
                params={"name": "api-0"},
                risk_reason="destructive",
            )
        )
    assert captured["auth"] == "Bearer xoxb-test-token"
    assert captured["body"]["channel"] == "C012345"
    assert any(b.get("type") == "actions" for b in captured["body"]["blocks"])
    assert meta.get("ok") is True
    # token must not appear in returned meta beyond boolean flag
    assert "xoxb" not in json.dumps(meta)


def test_http_decide_helper(tmp_path: Path):
    store = FileApprovalStore(tmp_path)
    from aiops_agent.hitl.models import ApprovalRequest

    req = ApprovalRequest(provider="aws", action="scale_asg", params={})
    store.put(req)
    out = _apply_decision(store, req.approval_id, "approve", approver="alice")
    assert out["ok"] is True
    assert out["approval"]["status"] == "approved"
    assert out["approval"]["approver"] == "alice"


def test_cli_hitl_decide(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AIOPS_HITL_STORE_DIR", str(tmp_path))
    from aiops_agent.cli import main
    from aiops_agent.hitl.models import ApprovalRequest
    from aiops_agent.hitl.store import FileApprovalStore

    store = FileApprovalStore(tmp_path)
    req = ApprovalRequest(provider="k8s", action="restart_deployment")
    store.put(req)
    code = main(["--hitl-decide", req.approval_id, "deny", "--approver", "bob"])
    assert code == 0
    updated = store.get(req.approval_id)
    assert updated is not None
    assert updated.status == "denied"
    assert updated.approver == "bob"
