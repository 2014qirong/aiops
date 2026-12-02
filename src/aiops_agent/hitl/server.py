"""Minimal HTTP receiver for HITL decisions (webhook + Slack interactivity).

Usage::

    AIOPS_HITL_STORE_DIR=.aiops-hitl python -m aiops_agent.hitl.server --port 8787

Endpoints:

- ``POST /hitl/decide`` JSON ``{"approval_id","decision":"approve|deny","approver"?}``
- ``POST /slack/interactions`` Slack interactive payload (form ``payload=...``)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

from aiops_agent.hitl.store import FileApprovalStore


def _apply_decision(
    store: FileApprovalStore,
    approval_id: str,
    decision: str,
    *,
    approver: str | None = None,
) -> dict[str, Any]:
    decision = (decision or "").strip().lower()
    if decision in ("approve", "approved", "allow", "yes"):
        status = "approved"
    elif decision in ("deny", "denied", "reject", "no"):
        status = "denied"
    else:
        return {"ok": False, "error": f"invalid decision: {decision!r}"}
    updated = store.decide(
        approval_id,
        status=status,  # type: ignore[arg-type]
        approver=approver or "http",
        note=f"via http decision={decision}",
    )
    if updated is None:
        return {"ok": False, "error": "approval_id not found"}
    return {"ok": True, "approval": updated.to_dict()}


def make_handler(store: FileApprovalStore) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write("hitl-server: " + (fmt % args) + "\n")

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            if not raw:
                return {}
            return json.loads(raw.decode("utf-8"))

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0] in ("/health", "/"):
                self._send(200, {"ok": True, "service": "aiops-hitl"})
                return
            self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/hitl/decide":
                data = self._read_json()
                result = _apply_decision(
                    store,
                    str(data.get("approval_id") or ""),
                    str(data.get("decision") or ""),
                    approver=str(data.get("approver") or "webhook") or None,
                )
                self._send(200 if result.get("ok") else 400, result)
                return

            if path == "/slack/interactions":
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                form = parse_qs(raw.decode("utf-8"))
                payload_raw = (form.get("payload") or ["{}"])[0]
                payload = json.loads(payload_raw)
                actions = payload.get("actions") or []
                user = (payload.get("user") or {}).get("username") or (
                    (payload.get("user") or {}).get("id")
                )
                if not actions:
                    self._send(400, {"ok": False, "error": "no actions"})
                    return
                action = actions[0]
                action_id = action.get("action_id") or ""
                approval_id = action.get("value") or ""
                decision = "approve" if "approve" in action_id else "deny"
                result = _apply_decision(
                    store,
                    approval_id,
                    decision,
                    approver=str(user) if user else "slack",
                )
                # Slack expects a message update / ack; plain JSON is accepted for URLs.
                self._send(200 if result.get("ok") else 400, result)
                return

            self._send(404, {"ok": False, "error": "not found"})

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AIOps HITL decision HTTP server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument(
        "--store-dir",
        default=os.environ.get("AIOPS_HITL_STORE_DIR") or ".aiops-hitl",
        help="FileApprovalStore directory (shared with waiting agent)",
    )
    args = parser.parse_args(argv)
    os.environ["AIOPS_HITL_STORE_DIR"] = args.store_dir
    store = FileApprovalStore(args.store_dir)
    handler = make_handler(store)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(
        f"aiops HITL server on http://{args.host}:{args.port} store={args.store_dir}",
        file=sys.stderr,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("shutting down", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
