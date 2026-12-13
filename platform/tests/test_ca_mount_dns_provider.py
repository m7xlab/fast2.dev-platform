"""Data deployers hand the DNS provider to their charts, so the CoreDNS-only CA mount renders."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"deployers/services/data_services/{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("name", ["5.0_data_orchestration", "6.0_data_modeling", "8.0_data_analysis"])
@pytest.mark.parametrize("state,expected", [
    (SimpleNamespace(config={"secrets_dns_provider": "coredns"}), "coredns"),
    (SimpleNamespace(config={}), ""),
    (None, ""),
])
def test_dns_provider_comes_from_cli_state(name, state, expected):
    mod = _load(name)
    cls = next(c for c in vars(mod).values() if isinstance(c, type) and hasattr(c, "_dns_provider"))
    obj = cls.__new__(cls)
    obj.state = state
    assert obj._dns_provider() == expected


@pytest.mark.parametrize("chart", ["data_orchestration/template_values.yaml",
                                   "data_analysis/metabase/template_values.yaml"])
@pytest.mark.parametrize("dns,mounted", [("coredns", True), ("cloudflare", False), ("", False)])
def test_ca_mount_follows_dns_provider(chart, dns, mounted):
    import jinja2
    src = (ROOT / "charts/data_services_charts" / chart).read_text()
    out = jinja2.Environment(undefined=jinja2.ChainableUndefined, autoescape=jinja2.select_autoescape(
        default_for_string=False, default=False)).from_string(src).render(
        cloud_provider="self-managed", dns_provider=dns, customer="acme", dwh_type="motherduck")
    assert ("csi.cert-manager.io/issuer-name: acme-ca-issuer" in out) is mounted
