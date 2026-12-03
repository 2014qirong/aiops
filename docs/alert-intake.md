# Alert intake + denoise (MVP)

Webhook → normalize → fingerprint dedupe / label cluster → **one** incident-shaped Agent input.

Primary format: **Prometheus Alertmanager** webhook JSON (v4). Optional thin adapters: CloudWatch alarm JSON / Tencent Monitor-shaped objects.

## Point Alertmanager at aiops

```yaml
# alertmanager.yml (excerpt)
route:
  receiver: aiops
  group_by: ['alertname', 'namespace', 'service']
  group_wait: 30s
  group_interval: 5m
  repeat_interval: 4h

receivers:
  - name: aiops
    webhook_configs:
      - url: 'http://aiops-agent:9095/webhook/alerts'
        send_resolved: true
        http_config:
          # Prefer network policy / mTLS at the edge; do not put secrets in git.
          follow_redirects: false
```

Accepted POST paths: `/webhook/alerts`, `/webhook`, `/alerts/webhook`, `/`.

Health: `GET /healthz`.

Optional header to force adapter: `X-Aiops-Alert-Source: alertmanager|cloudwatch|tencent|generic`.

## Local smoke

```bash
pip install -e ".[dev]"

# File → incident JSON / prompt
aiops --ingest-alerts tests/fixtures/alerts/alertmanager_noisy.json --json

# HTTP receiver
aiops --alert-server --alert-host 0.0.0.0 --alert-port 9095

curl -sS -X POST http://127.0.0.1:9095/webhook/alerts \
  -H 'Content-Type: application/json' \
  --data-binary @tests/fixtures/alerts/alertmanager_noisy.json | jq .
```

Expected on the noisy fixture: `alert_count=5`, `unique_fingerprints=2`, `suppressed_duplicates=3`, one `prompt` suitable for `run_agent`.

## Library

```python
from aiops_agent.alerts import ingest_alerts, serve_alert_webhook
from aiops_agent import run_agent

agent_input = ingest_alerts(alertmanager_payload)
result = run_agent(agent_input.prompt)
# result["conclusion"] + result["evidence"] — one fault narrative + sample evidence
```

## Out of scope (this MVP)

- HITL approval channel (separate workstream)
- Planner LLM / runbook packages
- Online noise KPI dashboards (false-positive rate, suppress rate over time)
