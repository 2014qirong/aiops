"""Optional OpenAI-compatible LLM planner backend.

Activated when ``AIOPS_PLANNER_MODE`` is ``llm`` / ``auto`` and ``OPENAI_API_KEY``
(or ``AIOPS_LLM_API_KEY``) is set. Requires the optional ``llm`` extra
(``pip install -e ".[llm]"``). Any failure falls back to the rules planner —
callers never see a hard LLM dependency.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Callable

from aiops_agent.adapters.registry import AdapterRegistry, DEFAULT_REGISTRY
from aiops_agent.graph.planner import Plan, PlanStep, plan_actions_rules

# Env names (document in README; never commit values).
ENV_API_KEY = "OPENAI_API_KEY"
ENV_API_KEY_ALT = "AIOPS_LLM_API_KEY"
ENV_BASE_URL = "AIOPS_LLM_BASE_URL"
ENV_MODEL = "AIOPS_LLM_MODEL"
ENV_PLANNER_MODE = "AIOPS_PLANNER_MODE"

DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_BASE_URL = "https://api.openai.com/v1"

_SYSTEM_PROMPT = """You are an AIOps planner. Given an ops request and the available
tool catalog, choose the best next cloud/platform action.

Respond with ONLY a single JSON object (no markdown fences) matching:
{
  "provider": "<aws|azure|gcp|k8s|tencent>",
  "action": "<action name from catalog>",
  "params": { ... },
  "rationale": "<short reason>",
  "confidence": <0.0-1.0>,
  "steps": [  // optional multi-step plan; first step should match provider/action/params
    {"provider": "...", "action": "...", "params": {}, "rationale": "..."}
  ]
}

Rules:
- provider and action MUST appear in the catalog.
- Prefer read / inspect actions before mutating ones unless the user clearly asks to change state.
- Keep params minimal and typed as JSON (strings/numbers/bools).
- If unsure, pick the safest read action for the most likely provider.
"""


def llm_api_key(env: dict[str, str] | None = None) -> str | None:
    source = env if env is not None else os.environ
    for name in (ENV_API_KEY_ALT, ENV_API_KEY):
        value = (source.get(name) or "").strip()
        if value:
            return value
    return None


def llm_configured(env: dict[str, str] | None = None) -> bool:
    """True when an API key is present (does not check the openai package)."""
    return llm_api_key(env) is not None


def planner_mode(env: dict[str, str] | None = None) -> str:
    """Return ``rules`` | ``llm`` | ``auto`` (default ``auto``)."""
    source = env if env is not None else os.environ
    raw = (source.get(ENV_PLANNER_MODE) or "auto").strip().lower()
    if raw in {"rule", "rules", "heuristic", "heuristics"}:
        return "rules"
    if raw in {"llm", "openai", "model"}:
        return "llm"
    return "auto"


def should_use_llm(env: dict[str, str] | None = None) -> bool:
    mode = planner_mode(env)
    if mode == "rules":
        return False
    if mode == "llm":
        return True
    return llm_configured(env)


def _catalog_for_prompt(registry: AdapterRegistry) -> str:
    lines: list[str] = []
    for item in registry.catalog():
        lines.append(
            f"- {item['provider']}.{item['action']} "
            f"(risk={item['risk']}, mutating={item['mutating']}): {item['description']}"
        )
    return "\n".join(lines) if lines else "(empty catalog)"


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise
        data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("LLM plan must be a JSON object")
    return data


def _validate_against_catalog(
    provider: str,
    action: str,
    params: dict[str, Any],
    *,
    registry: AdapterRegistry,
) -> tuple[str, str, dict[str, Any]]:
    adapter = registry.get(provider)
    if adapter is None:
        raise ValueError(f"unknown provider from LLM: {provider!r}")
    cloud_action = adapter.get_action(action)
    if cloud_action is None:
        raise ValueError(f"unknown action from LLM: {provider}.{action}")
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    # Keep only JSON-serializable scalars / nested dicts-lists as-is.
    cleaned = {str(k): v for k, v in params.items()}
    return provider, action, cleaned


def plan_from_llm_payload(
    data: dict[str, Any],
    *,
    registry: AdapterRegistry | None = None,
) -> Plan:
    """Parse + validate a structured LLM JSON payload into a ``Plan``."""
    registry = registry or DEFAULT_REGISTRY
    provider = str(data.get("provider") or "").strip()
    action = str(data.get("action") or "").strip()
    params = data.get("params") or {}
    rationale = str(data.get("rationale") or "llm plan").strip() or "llm plan"
    try:
        confidence = float(data.get("confidence", 0.7))
    except (TypeError, ValueError):
        confidence = 0.7
    confidence = max(0.0, min(1.0, confidence))

    provider, action, params = _validate_against_catalog(
        provider, action, params, registry=registry
    )

    steps: list[PlanStep] | None = None
    raw_steps = data.get("steps")
    if isinstance(raw_steps, list) and raw_steps:
        parsed: list[PlanStep] = []
        for raw in raw_steps:
            if not isinstance(raw, dict):
                continue
            sp = str(raw.get("provider") or provider).strip()
            sa = str(raw.get("action") or "").strip()
            sparams = raw.get("params") or {}
            sp, sa, sparams = _validate_against_catalog(
                sp, sa, sparams, registry=registry
            )
            parsed.append(
                PlanStep(
                    provider=sp,
                    action=sa,
                    params=sparams,
                    rationale=str(raw.get("rationale") or "").strip(),
                )
            )
        if parsed:
            steps = parsed
            # Align primary fields with the first step when LLM omitted them.
            provider, action, params = parsed[0].provider, parsed[0].action, parsed[0].params

    return Plan(
        provider=provider,
        action=action,
        params=params,
        rationale=rationale,
        confidence=confidence,
        steps=steps,
        backend="llm",
    )


def _chat_completion(
    *,
    api_key: str,
    base_url: str,
    model: str,
    system: str,
    user: str,
) -> str:
    """Call OpenAI-compatible chat completions; lazy-import the SDK."""
    try:
        from openai import OpenAI  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - exercised via mock path
        raise RuntimeError(
            'openai package missing; install with: pip install -e ".[llm]"'
        ) from exc

    client = OpenAI(api_key=api_key, base_url=base_url.rstrip("/") or DEFAULT_BASE_URL)
    response = client.chat.completions.create(
        model=model,
        temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    content = response.choices[0].message.content
    if not content:
        raise RuntimeError("empty LLM response")
    return content


CompletionFn = Callable[..., str]


def plan_actions_llm(
    text: str,
    *,
    registry: AdapterRegistry | None = None,
    error_context: str | None = None,
    env: dict[str, str] | None = None,
    completion_fn: CompletionFn | None = None,
) -> Plan:
    """Produce a plan via LLM. Raises on misconfiguration / invalid output.

    ``completion_fn`` is injectable for unit tests (no live paid calls).
    """
    registry = registry or DEFAULT_REGISTRY
    source = env if env is not None else dict(os.environ)
    api_key = llm_api_key(source)
    if not api_key:
        raise RuntimeError("LLM API key not configured")

    base_url = (source.get(ENV_BASE_URL) or DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
    model = (source.get(ENV_MODEL) or DEFAULT_MODEL).strip() or DEFAULT_MODEL

    user_parts = [f"Ops request:\n{text.strip()}"]
    if error_context:
        user_parts.append(f"Prior error context:\n{error_context.strip()}")
    user_parts.append(f"Tool catalog:\n{_catalog_for_prompt(registry)}")
    user_prompt = "\n\n".join(user_parts)

    fn = completion_fn or _chat_completion
    raw = fn(
        api_key=api_key,
        base_url=base_url,
        model=model,
        system=_SYSTEM_PROMPT,
        user=user_prompt,
    )
    data = _extract_json(raw)
    return plan_from_llm_payload(data, registry=registry)


def plan_actions_with_fallback(
    text: str,
    *,
    registry: AdapterRegistry | None = None,
    error_context: str | None = None,
    env: dict[str, str] | None = None,
    completion_fn: CompletionFn | None = None,
) -> Plan:
    """Try LLM when enabled; on any failure return the rules plan."""
    registry = registry or DEFAULT_REGISTRY
    if not should_use_llm(env):
        return plan_actions_rules(text, registry=registry, error_context=error_context)
    try:
        return plan_actions_llm(
            text,
            registry=registry,
            error_context=error_context,
            env=env,
            completion_fn=completion_fn,
        )
    except Exception:
        # Silent fallback keeps the closed loop deterministic without keys / on API errors.
        return plan_actions_rules(text, registry=registry, error_context=error_context)
