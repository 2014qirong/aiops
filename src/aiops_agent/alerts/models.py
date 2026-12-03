"""Normalized alert / incident shapes for intake → Agent input."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class NormalizedAlert:
    """Provider-agnostic single alert after adapter normalize."""

    fingerprint: str
    alertname: str
    status: str
    severity: str = "unknown"
    labels: dict[str, str] = field(default_factory=dict)
    annotations: dict[str, str] = field(default_factory=dict)
    starts_at: str | None = None
    ends_at: str | None = None
    source: str = "unknown"
    raw_ref: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Incident:
    """One clustered / de-duplicated incident from many raw alerts."""

    incident_id: str
    title: str
    summary: str
    status: str
    severity: str
    cluster_key: str
    labels: dict[str, str] = field(default_factory=dict)
    alert_count: int = 0
    unique_fingerprints: int = 0
    sample_alerts: list[NormalizedAlert] = field(default_factory=list)
    suppressed_count: int = 0
    source: str = "unknown"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["sample_alerts"] = [a.to_dict() for a in self.sample_alerts]
        return payload


@dataclass
class AgentIncidentInput:
    """Single Agent turn input derived from one incident cluster.

    ``prompt`` is what ``run_agent`` consumes; ``incident`` is structured
    evidence for CLI / webhook responses / later planner enrichment.
    """

    prompt: str
    incident: Incident
    noise_reduction: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt": self.prompt,
            "incident": self.incident.to_dict(),
            "noise_reduction": dict(self.noise_reduction),
        }
