"""Planner unit tests: rules regression + mocked LLM path (no live paid calls)."""

from __future__ import annotations

import json
import os

import pytest

from aiops_agent.graph.llm_planner import (
    llm_configured,
    plan_actions_llm,
    plan_actions_with_fallback,
    plan_from_llm_payload,
    planner_mode,
    should_use_llm,
)
from aiops_agent.graph.planner import (
    Plan,
    force_rules_planner_mode,
    plan_actions,
    plan_actions_rules,
)


def test_rules_plan_k8s_pods_unchanged():
    plan = plan_actions_rules("List pods in namespace default")
    assert plan.provider == "k8s"
    assert plan.action == "get_pods"
    assert plan.params.get("namespace") == "default"
    assert plan.backend == "rules"


def test_rules_plan_aws_alarms():
    plan = plan_actions_rules("List AWS CloudWatch alarms that are firing")
    assert plan.provider == "aws"
    assert plan.action == "describe_alarms"


def test_plan_actions_defaults_to_rules_without_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("AIOPS_LLM_API_KEY", raising=False)
    monkeypatch.delenv("AIOPS_PLANNER_MODE", raising=False)
    plan = plan_actions("Show me pods that are crashing in namespace default")
    assert plan.backend == "rules"
    assert plan.provider == "k8s"
    assert plan.action == "get_pods"


def test_force_rules_planner_mode_ignores_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-used")
    monkeypatch.setenv("AIOPS_PLANNER_MODE", "llm")

    def boom(**_kwargs):  # pragma: no cover - must not be called
        raise AssertionError("LLM must not be invoked under force_rules_planner_mode")

    with force_rules_planner_mode():
        assert planner_mode() == "rules"
        assert should_use_llm() is False
        plan = plan_actions(
            "List AWS CloudWatch alarms",
            completion_fn=boom,
        )
    assert plan.backend == "rules"
    assert plan.action == "describe_alarms"


def test_should_use_llm_auto_and_modes(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("AIOPS_LLM_API_KEY", raising=False)
    monkeypatch.setenv("AIOPS_PLANNER_MODE", "auto")
    assert should_use_llm() is False
    assert llm_configured() is False

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert llm_configured() is True
    assert should_use_llm() is True

    monkeypatch.setenv("AIOPS_PLANNER_MODE", "rules")
    assert should_use_llm() is False

    monkeypatch.setenv("AIOPS_PLANNER_MODE", "llm")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert should_use_llm() is True  # mode forces attempt; facade still falls back


def test_plan_from_llm_payload_single_and_steps():
    data = {
        "provider": "k8s",
        "action": "get_events",
        "params": {"namespace": "prod"},
        "rationale": "look at warnings",
        "confidence": 0.91,
        "steps": [
            {
                "provider": "k8s",
                "action": "get_events",
                "params": {"namespace": "prod"},
                "rationale": "events first",
            },
            {
                "provider": "k8s",
                "action": "get_pods",
                "params": {"namespace": "prod"},
                "rationale": "then pods",
            },
        ],
    }
    plan = plan_from_llm_payload(data)
    assert plan.backend == "llm"
    assert plan.provider == "k8s"
    assert plan.action == "get_events"
    assert plan.params["namespace"] == "prod"
    assert plan.steps is not None and len(plan.steps) == 2
    assert plan.steps[1].action == "get_pods"
    as_dict = plan.to_dict()
    assert as_dict["backend"] == "llm"
    assert len(as_dict["steps"]) == 2


def test_plan_from_llm_payload_rejects_unknown_action():
    with pytest.raises(ValueError, match="unknown action"):
        plan_from_llm_payload(
            {
                "provider": "k8s",
                "action": "format_cluster",
                "params": {},
                "rationale": "bad",
                "confidence": 0.5,
            }
        )


def test_llm_path_with_mock_completion():
    payload = {
        "provider": "aws",
        "action": "describe_alarms",
        "params": {},
        "rationale": "alarms from LLM",
        "confidence": 0.88,
    }

    def fake_completion(**_kwargs) -> str:
        return json.dumps(payload)

    plan = plan_actions_llm(
        "Check AWS CloudWatch alarms",
        env={
            "OPENAI_API_KEY": "sk-test",
            "AIOPS_PLANNER_MODE": "llm",
            "AIOPS_LLM_MODEL": "gpt-4o-mini",
        },
        completion_fn=fake_completion,
    )
    assert isinstance(plan, Plan)
    assert plan.backend == "llm"
    assert plan.provider == "aws"
    assert plan.action == "describe_alarms"
    assert plan.rationale == "alarms from LLM"


def test_llm_fallback_on_invalid_json():
    def bad_completion(**_kwargs) -> str:
        return "not-json-at-all"

    plan = plan_actions_with_fallback(
        "List pods in namespace default",
        env={"OPENAI_API_KEY": "sk-test", "AIOPS_PLANNER_MODE": "llm"},
        completion_fn=bad_completion,
    )
    assert plan.backend == "rules"
    assert plan.action == "get_pods"


def test_llm_fallback_when_package_or_call_raises():
    def exploding(**_kwargs) -> str:
        raise RuntimeError("network down")

    plan = plan_actions(
        "List Azure Monitor alerts",
        completion_fn=exploding,
    )
    # Without forcing llm mode + key, plan_actions stays on rules.
    # Force llm via env through with_fallback:
    plan2 = plan_actions_with_fallback(
        "List Azure Monitor alerts",
        env={"AIOPS_LLM_API_KEY": "sk-alt", "AIOPS_PLANNER_MODE": "auto"},
        completion_fn=exploding,
    )
    assert plan.backend == "rules"
    assert plan2.backend == "rules"
    assert plan2.provider == "azure"


def test_markdown_fenced_llm_json_is_parsed():
    def fenced(**_kwargs) -> str:
        return """```json
{"provider":"gcp","action":"list_incidents","params":{},"rationale":"incidents","confidence":0.8}
```"""

    plan = plan_actions_llm(
        "Show GCP incidents",
        env={"OPENAI_API_KEY": "sk-test"},
        completion_fn=fenced,
    )
    assert plan.provider == "gcp"
    assert plan.action == "list_incidents"
    assert plan.backend == "llm"


def test_force_rules_restores_previous_env():
    os.environ["AIOPS_PLANNER_MODE"] = "auto"
    try:
        with force_rules_planner_mode():
            assert os.environ["AIOPS_PLANNER_MODE"] == "rules"
        assert os.environ["AIOPS_PLANNER_MODE"] == "auto"
    finally:
        os.environ.pop("AIOPS_PLANNER_MODE", None)
