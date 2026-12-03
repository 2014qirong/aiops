from aiops_agent.adapters.aws import force_aws_stub_mode
from aiops_agent.adapters.azure import force_azure_stub_mode
from aiops_agent.adapters.gcp import force_gcp_stub_mode
from aiops_agent.adapters.k8s import force_k8s_stub_mode
from aiops_agent.adapters.tencent import force_tencent_stub_mode
from aiops_agent.graph.graph import run_agent


def test_high_risk_write_denied_without_hitl():
    # Keep deterministic even if host has kubeconfig / AWS / Azure / GCP / Tencent creds.
    with force_k8s_stub_mode(), force_aws_stub_mode(), force_azure_stub_mode(), force_gcp_stub_mode(), force_tencent_stub_mode():
        result = run_agent("Restart the api deployment in production namespace")
    assert result["hitl_required"] or result["risk_decision"] in {"hitl", "fallback"}
    assert result["is_fallback"] is True
    assert result["hitl_approved"] in (False, None)
    # no mutating success without approval
    steps = [e["step"] for e in result["evidence"]]
    assert "hitl" in steps or "fallback" in steps


def test_high_risk_write_approved_via_callback():
    # Keep deterministic even if host has kubeconfig / AWS / Azure / GCP / Tencent creds.
    with force_k8s_stub_mode(), force_aws_stub_mode(), force_azure_stub_mode(), force_gcp_stub_mode(), force_tencent_stub_mode():
        result = run_agent(
            "Restart the api deployment in default namespace",
            hitl_callback=lambda _payload: True,
        )
    assert result["hitl_approved"] is True
    assert result["execution_result"]["ok"] is True
    assert result["execution_result"]["action"] == "restart_deployment"
    assert result["is_fallback"] is False


def test_scale_requires_hitl_on_aws():
    # Keep deterministic even if host has kubeconfig / AWS / Azure / GCP / Tencent creds.
    with force_k8s_stub_mode(), force_aws_stub_mode(), force_azure_stub_mode(), force_gcp_stub_mode(), force_tencent_stub_mode():
        result = run_agent(
            "Scale the AWS ASG web-asg capacity",
            hitl_callback=lambda _p: False,
        )
    assert result["provider"] == "aws"
    assert result["is_fallback"] is True
