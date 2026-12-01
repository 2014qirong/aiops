from aiops_agent.adapters.aws import AWSAdapter
from aiops_agent.adapters.azure import AzureAdapter
from aiops_agent.adapters.gcp import GCPAdapter
from aiops_agent.adapters.k8s import K8sAdapter, force_k8s_stub_mode
from aiops_agent.adapters.registry import AdapterRegistry


def test_registry_has_four_providers():
    reg = AdapterRegistry()
    assert set(reg.providers()) == {"aws", "azure", "gcp", "k8s"}


def test_stub_execute_without_credentials():
    # Force K8s stub so a host kubeconfig never triggers live API calls in unit tests.
    with force_k8s_stub_mode():
        for adapter_cls in (AWSAdapter, AzureAdapter, GCPAdapter, K8sAdapter):
            adapter = adapter_cls()
            actions = adapter.list_actions()
            assert actions
            read = next(a for a in actions if not a.mutating)
            result = adapter.execute(read)
            assert result.ok
            if adapter_cls is K8sAdapter:
                assert result.stub is True
            else:
                assert result.stub is True or adapter.available()


def test_catalog_entries_include_risk():
    catalog = AdapterRegistry().catalog()
    assert len(catalog) >= 8
    assert all("provider" in c and "risk" in c for c in catalog)
