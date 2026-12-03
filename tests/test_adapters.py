from aiops_agent.adapters.aws import AWSAdapter, force_aws_stub_mode
from aiops_agent.adapters.azure import AzureAdapter, force_azure_stub_mode
from aiops_agent.adapters.gcp import GCPAdapter, force_gcp_stub_mode
from aiops_agent.adapters.k8s import K8sAdapter, force_k8s_stub_mode
from aiops_agent.adapters.registry import AdapterRegistry
from aiops_agent.adapters.tencent import TencentAdapter, force_tencent_stub_mode


def test_registry_has_five_providers():
    reg = AdapterRegistry()
    assert set(reg.providers()) == {"aws", "azure", "gcp", "k8s", "tencent"}


def test_qcloud_alias_resolves_to_tencent():
    reg = AdapterRegistry()
    assert reg.get("qcloud") is reg.get("tencent")
    assert reg.get("qcloud") is not None


def test_stub_execute_without_credentials():
    # Force stub so host kubeconfig / AWS / Azure / GCP / Tencent keys never trigger live API calls.
    with force_k8s_stub_mode(), force_aws_stub_mode(), force_azure_stub_mode(), force_gcp_stub_mode(), force_tencent_stub_mode():
        for adapter_cls in (AWSAdapter, AzureAdapter, GCPAdapter, K8sAdapter, TencentAdapter):
            adapter = adapter_cls()
            actions = adapter.list_actions()
            assert actions
            read = next(a for a in actions if not a.mutating)
            result = adapter.execute(read)
            assert result.ok
            assert result.stub is True


def test_catalog_entries_include_risk():
    catalog = AdapterRegistry().catalog()
    assert len(catalog) >= 8
    assert all("provider" in c and "risk" in c for c in catalog)
    providers = {c["provider"] for c in catalog}
    assert "tencent" in providers
