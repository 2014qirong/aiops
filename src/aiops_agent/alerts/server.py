"""Minimal Alertmanager-compatible webhook HTTP receiver (stdlib only)."""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import urlparse

from aiops_agent.alerts.pipeline import ingest_alerts

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9095
WEBHOOK_PATHS = frozenset({"/", "/webhook", "/webhook/alerts", "/alerts/webhook"})


OnIncident = Callable[[dict[str, Any]], None]


def _json_bytes(payload: dict[str, Any], *, status: int = 200) -> tuple[int, bytes]:
    body = json.dumps(payload, indent=2, default=str).encode("utf-8")
    return status, body


class AlertWebhookHandler(BaseHTTPRequestHandler):
    """POST JSON → normalize/cluster → incident JSON.

    Optional ``server.on_incident`` callback receives the AgentIncidentInput dict
    (used by CLI to optionally invoke ``run_agent``).
    """

    server_version = "aiops-alert-intake/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        if not raw:
            return {}
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def _write(self, status: int, body: bytes, *, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in {"/healthz", "/readyz", "/-/healthy"}:
            status, body = _json_bytes({"ok": True, "service": "aiops-alert-intake"})
            self._write(status, body)
            return
        status, body = _json_bytes(
            {
                "service": "aiops-alert-intake",
                "post_paths": sorted(WEBHOOK_PATHS),
                "hint": "POST Alertmanager webhook JSON to /webhook/alerts",
            }
        )
        self._write(status, body)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path not in WEBHOOK_PATHS:
            status, body = _json_bytes({"ok": False, "error": f"unsupported path: {path}"}, status=404)
            self._write(status, body)
            return
        try:
            payload = self._read_json()
        except (ValueError, json.JSONDecodeError) as exc:
            status, body = _json_bytes({"ok": False, "error": f"invalid json: {exc}"}, status=400)
            self._write(status, body)
            return

        source = self.headers.get("X-Aiops-Alert-Source") or None
        result = ingest_alerts(payload, source=source)
        response = {
            "ok": True,
            "prompt": result.prompt,
            "incident": result.incident.to_dict(),
            "noise_reduction": result.noise_reduction,
        }
        on_incident = getattr(self.server, "on_incident", None)
        if callable(on_incident):
            try:
                on_incident(result.to_dict())
            except Exception as exc:  # noqa: BLE001 — surface callback errors to client
                response["callback_error"] = str(exc)

        status, body = _json_bytes(response)
        self._write(status, body)


class AlertWebhookServer(ThreadingHTTPServer):
    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        on_incident: OnIncident | None = None,
    ) -> None:
        super().__init__(server_address, AlertWebhookHandler)
        self.on_incident = on_incident


def serve_alert_webhook(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    on_incident: OnIncident | None = None,
) -> None:
    """Block forever serving Alertmanager webhooks."""
    httpd = AlertWebhookServer((host, port), on_incident=on_incident)
    sys.stderr.write(f"aiops alert webhook listening on http://{host}:{port}/webhook/alerts\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        sys.stderr.write("\nshutting down alert webhook\n")
    finally:
        httpd.server_close()
