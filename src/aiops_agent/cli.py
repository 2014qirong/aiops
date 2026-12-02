"""CLI entrypoint: `aiops "show crashing pods"` or `python -m aiops_agent.cli`."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from aiops_agent.adapters.registry import DEFAULT_REGISTRY
from aiops_agent.graph.graph import run_agent
from aiops_agent.production.eval import GOLDEN_SET, run_eval, write_report
from aiops_agent.production.shadow import SHADOW_SET, run_shadow, write_shadow_report


def _approve_all(payload: dict) -> bool:
    print(
        f"[HITL] auto-approve (demo): {payload.get('provider')}:{payload.get('action')}",
        file=sys.stderr,
    )
    return True


def _deny_all(payload: dict) -> bool:
    print(f"[HITL] deny: {payload.get('provider')}:{payload.get('action')}", file=sys.stderr)
    return False


def _hitl_decide(approval_id: str, decision: str, approver: str | None) -> int:
    from aiops_agent.hitl.store import FileApprovalStore

    store = FileApprovalStore()
    decision_l = decision.strip().lower()
    if decision_l in ("approve", "approved", "allow", "yes"):
        status = "approved"
    elif decision_l in ("deny", "denied", "reject", "no"):
        status = "denied"
    else:
        print(f"Invalid decision {decision!r}; use approve|deny", file=sys.stderr)
        return 2
    updated = store.decide(
        approval_id,
        status=status,  # type: ignore[arg-type]
        approver=approver or os.environ.get("USER") or "cli",
        note=f"cli decision={decision_l}",
    )
    if updated is None:
        print(f"approval_id not found: {approval_id}", file=sys.stderr)
        return 1
    print(json.dumps(updated.to_dict(), indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Multi-cloud AIOps agent")
    parser.add_argument("prompt", nargs="?", help="Natural-language ops request")
    parser.add_argument(
        "--hitl",
        choices=("approve", "deny", "none", "slack", "webhook", "file"),
        default="none",
        help=(
            "HITL policy/channel for high-risk writes "
            "(approve|deny|none = sync callback; slack|webhook|file = notify+wait)"
        ),
    )
    parser.add_argument(
        "--hitl-timeout",
        type=float,
        default=None,
        help="Seconds to wait for Slack/webhook/file decision (default env AIOPS_HITL_TIMEOUT or 300)",
    )
    parser.add_argument(
        "--hitl-decide",
        nargs=2,
        metavar=("APPROVAL_ID", "DECISION"),
        help="Record approve|deny for a pending approval (file store); unblocks waiting agent",
    )
    parser.add_argument(
        "--approver",
        default=None,
        help="Approver identity recorded with --hitl-decide (default $USER)",
    )
    parser.add_argument(
        "--hitl-server",
        action="store_true",
        help="Run HITL HTTP decide server (webhook / Slack interactions)",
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
    parser.add_argument("--json", action="store_true", help="Emit full JSON result")
    args = parser.parse_args(argv)

    if args.hitl_server:
        from aiops_agent.hitl.server import main as hitl_server_main

        return hitl_server_main([])

    if args.hitl_decide:
        approval_id, decision = args.hitl_decide
        return _hitl_decide(approval_id, decision, args.approver)

    if args.catalog:
        print(json.dumps(DEFAULT_REGISTRY.catalog(), indent=2))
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
            "--hitl-decide / --hitl-server"
        )

    hitl_cb = None
    hitl_channel = None
    if args.hitl == "approve":
        hitl_cb = _approve_all
    elif args.hitl == "deny":
        hitl_cb = _deny_all
    elif args.hitl in ("slack", "webhook", "file"):
        hitl_channel = args.hitl
        # Ensure file store so --hitl-decide can unblock this process.
        os.environ.setdefault("AIOPS_HITL_STORE_DIR", str(Path.cwd() / ".aiops-hitl"))

    # Single-prompt shadow: also honor AIOPS_SHADOW_MODE=1 / --shadow-prompt
    from aiops_agent.production.shadow import shadow_enabled

    use_shadow = bool(args.shadow_prompt) or shadow_enabled()
    result = run_agent(
        args.prompt,
        hitl_callback=hitl_cb,
        hitl_channel=hitl_channel,
        hitl_timeout_sec=args.hitl_timeout,
        shadow_mode=use_shadow,
    )
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print(result.get("conclusion"))
        print("--- evidence ---")
        for item in result.get("evidence") or []:
            print(
                f"  [{item.get('step')}] ok={item.get('ok')} "
                f"{item.get('provider') or ''} {item.get('action') or ''}"
            )
        if result.get("hitl_approval_id"):
            print(
                f"(hitl status={result.get('hitl_status')} "
                f"id={result.get('hitl_approval_id')} "
                f"approver={result.get('hitl_approver')})"
            )
        if result.get("shadow_suppressed"):
            print("(shadow_suppressed=True — write proposed, not executed)")
        if result.get("is_fallback"):
            print("(is_fallback=True)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
