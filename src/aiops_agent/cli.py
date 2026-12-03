"""CLI entrypoint: `aiops "show crashing pods"` or `python -m aiops_agent.cli`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from aiops_agent.adapters.registry import DEFAULT_REGISTRY
from aiops_agent.graph.graph import run_agent
from aiops_agent.production.eval import GOLDEN_SET, run_eval, write_report
from aiops_agent.production.shadow import SHADOW_SET, run_shadow, write_shadow_report


def _approve_all(payload: dict) -> bool:
    print(f"[HITL] auto-approve (demo): {payload.get('provider')}:{payload.get('action')}", file=sys.stderr)
    return True


def _deny_all(payload: dict) -> bool:
    print(f"[HITL] deny: {payload.get('provider')}:{payload.get('action')}", file=sys.stderr)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Multi-cloud AIOps agent")
    parser.add_argument("prompt", nargs="?", help="Natural-language ops request")
    parser.add_argument(
        "--hitl",
        choices=("approve", "deny", "none"),
        default="none",
        help="HITL policy for high-risk writes (default: none → deny)",
    )
    parser.add_argument("--catalog", action="store_true", help="Print adapter action catalog")
    parser.add_argument(
        "--eval",
        action="store_true",
        help="Run golden-set evaluation harness (deterministic; no cloud/LLM keys)",
    )
    parser.add_argument(
        "--shadow",
        action="store_true",
        help=(
            "Run Shadow Mode harness: propose actions, suppress high-risk writes, "
            "compare vs human/operator reference SOP (deterministic; no cloud/LLM keys)"
        ),
    )
    parser.add_argument(
        "--report-dir",
        default="artifacts",
        help="Directory for eval/shadow report JSON/Markdown (default: artifacts/)",
    )
    parser.add_argument(
        "--category",
        default=None,
        help=(
            "Optional category filter. "
            "Eval: guardrail|read|write_hitl|provider|observer. "
            "Shadow: guardrail|read|write|provider."
        ),
    )
    parser.add_argument(
        "--shadow-prompt",
        action="store_true",
        help="With a prompt: run one turn in shadow mode (writes suppressed)",
    )
    parser.add_argument(
        "--ingest-alerts",
        metavar="FILE",
        help=(
            "Normalize + cluster/dedupe an Alertmanager (or thin cloud) webhook "
            "JSON file into one incident-shaped Agent input"
        ),
    )
    parser.add_argument(
        "--alert-source",
        default=None,
        help="Optional source override for --ingest-alerts: alertmanager|cloudwatch|tencent|generic",
    )
    parser.add_argument(
        "--alert-run",
        action="store_true",
        help="With --ingest-alerts: also run the agent on the derived prompt",
    )
    parser.add_argument(
        "--alert-server",
        action="store_true",
        help="Serve Alertmanager-compatible webhook (POST /webhook/alerts)",
    )
    parser.add_argument(
        "--alert-host",
        default="127.0.0.1",
        help="Bind host for --alert-server (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--alert-port",
        type=int,
        default=9095,
        help="Bind port for --alert-server (default: 9095)",
    )
    parser.add_argument("--json", action="store_true", help="Emit full JSON result")
    args = parser.parse_args(argv)

    if args.catalog:
        print(json.dumps(DEFAULT_REGISTRY.catalog(), indent=2))
        return 0

    if args.alert_server:
        from aiops_agent.alerts.server import serve_alert_webhook

        serve_alert_webhook(host=args.alert_host, port=args.alert_port)
        return 0

    if args.ingest_alerts:
        from aiops_agent.alerts.pipeline import ingest_alert_file

        incident_input = ingest_alert_file(args.ingest_alerts, source=args.alert_source)
        payload = incident_input.to_dict()
        if args.alert_run:
            hitl_cb = None
            if args.hitl == "approve":
                hitl_cb = _approve_all
            elif args.hitl == "deny":
                hitl_cb = _deny_all
            from aiops_agent.production.shadow import shadow_enabled

            use_shadow = bool(args.shadow_prompt) or shadow_enabled()
            agent_result = run_agent(
                incident_input.prompt,
                hitl_callback=hitl_cb,
                shadow_mode=use_shadow,
            )
            payload["agent_result"] = agent_result
        if args.json or args.alert_run:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(incident_input.prompt)
            print("--- incident ---")
            print(
                f"  id={incident_input.incident.incident_id} "
                f"title={incident_input.incident.title} "
                f"raw={incident_input.incident.alert_count} "
                f"unique={incident_input.incident.unique_fingerprints} "
                f"suppressed={incident_input.incident.suppressed_count}"
            )
            print("--- noise_reduction ---")
            print(json.dumps(incident_input.noise_reduction, indent=2, default=str))
        return 0

    if args.eval and args.shadow:
        print("Choose either --eval or --shadow, not both", file=sys.stderr)
        return 2

    if args.eval:
        cases = GOLDEN_SET
        if args.category:
            cases = [c for c in GOLDEN_SET if c.category == args.category]
            if not cases:
                print(f"No eval cases for category={args.category!r}", file=sys.stderr)
                return 2
        results, metrics = run_eval(cases)
        paths = write_report(results, metrics, output_dir=Path(args.report_dir))
        payload = {
            "metrics": metrics.to_dict(),
            "results": [
                {"id": r.case_id, "passed": r.passed, "failures": r.failures, "checks": r.checks}
                for r in results
            ],
            "report": {k: str(v) for k, v in paths.items()},
        }
        print(json.dumps(payload, indent=2, default=str))
        print(
            f"\nEval: {metrics.passed}/{metrics.total} passed "
            f"(rate={metrics.pass_rate:.1%}); "
            f"reports → {paths['json']}, {paths['markdown']}",
            file=sys.stderr,
        )
        return 0 if metrics.failed == 0 else 1

    if args.shadow:
        cases = SHADOW_SET
        if args.category:
            cases = [c for c in SHADOW_SET if c.category == args.category]
            if not cases:
                print(f"No shadow cases for category={args.category!r}", file=sys.stderr)
                return 2
        results, metrics = run_shadow(cases)
        paths = write_shadow_report(results, metrics, output_dir=Path(args.report_dir))
        payload = {
            "metrics": metrics.to_dict(),
            "results": [
                {
                    "id": r.case_id,
                    "agreed": r.agreed,
                    "notes": r.comparison.notes,
                    "disagreements": [d.to_dict() for d in r.comparison.diffs if not d.agreed],
                }
                for r in results
            ],
            "report": {k: str(v) for k, v in paths.items()},
        }
        print(json.dumps(payload, indent=2, default=str))
        print(
            f"\nShadow: {metrics.agreed}/{metrics.total} agreed "
            f"(rate={metrics.agreement_rate:.1%}); "
            f"write_suppress={metrics.write_suppress_rate}; "
            f"reports → {paths['json']}, {paths['markdown']}",
            file=sys.stderr,
        )
        return 0 if metrics.disagreed == 0 else 1

    if not args.prompt:
        parser.error(
            "prompt is required unless --catalog / --eval / --shadow / "
            "--ingest-alerts / --alert-server"
        )

    hitl_cb = None
    if args.hitl == "approve":
        hitl_cb = _approve_all
    elif args.hitl == "deny":
        hitl_cb = _deny_all

    # Single-prompt shadow: also honor AIOPS_SHADOW_MODE=1 / --shadow-prompt
    from aiops_agent.production.shadow import shadow_enabled

    use_shadow = bool(args.shadow_prompt) or shadow_enabled()
    result = run_agent(args.prompt, hitl_callback=hitl_cb, shadow_mode=use_shadow)
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print(result.get("conclusion"))
        print("--- evidence ---")
        for item in result.get("evidence") or []:
            print(f"  [{item.get('step')}] ok={item.get('ok')} {item.get('provider') or ''} {item.get('action') or ''}")
        if result.get("shadow_suppressed"):
            print("(shadow_suppressed=True — write proposed, not executed)")
        if result.get("is_fallback"):
            print("(is_fallback=True)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
