#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tests for the cert-manager provider catalog and wizard.

Run with::

    cd platform
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import types
import unittest
from unittest import mock

import pytest

from cli.cert_providers import (
    ALL_PROVIDERS,
    LETSENCRYPT_CLOUDFLARE,
    LETSENCRYPT_ROUTE53,
    SELF_SIGNED,
    defaults_for_cloud,
    provider_by_slug,
)
from cli.wizard import collect_cert_manager_config


class TestCertProviderCatalog(unittest.TestCase):
    def test_selfsigned_has_no_inputs(self) -> None:
        self.assertEqual(SELF_SIGNED.required_inputs, ())

    def test_selfsigned_is_default_for_onprem(self) -> None:
        # Changed: self-managed now defaults to Let's Encrypt + Cloudflare
        # (fast2.dev is on Cloudflare, even an on-prem cluster can use
        # the DNS-01 challenge). Self-signed is still offered as a
        # fallback for air-gapped setups.
        default, alts = defaults_for_cloud("self-managed")
        self.assertEqual(default.slug, "letsencrypt-cloudflare")
        self.assertIn(SELF_SIGNED, alts)

    def test_gcp_default_is_letsencrypt_google(self) -> None:
        # Cloud DNS DNS-01 via Workload Identity is the production pick on GCP
        default, alts = defaults_for_cloud("gcp")
        self.assertEqual(default.slug, "letsencrypt-google")
        self.assertIn("letsencrypt-cloudflare", [p.slug for p in alts])

    def test_aws_default_is_letsencrypt_route53(self) -> None:
        default, _ = defaults_for_cloud("aws")
        self.assertEqual(default.slug, "letsencrypt-route53")

    def test_azure_default_is_letsencrypt_azure(self) -> None:
        default, _ = defaults_for_cloud("azure")
        self.assertEqual(default.slug, "letsencrypt-azure")

    def test_alternatives_include_selfsigned_for_cloud(self) -> None:
        # Even on cloud, self-signed should be an option (POC / dev).
        for c in ("gcp", "aws", "azure"):
            _, alts = defaults_for_cloud(c)
            self.assertIn(SELF_SIGNED, alts, msg=f"{c} should offer self-signed as fallback")

    def test_secret_inputs_have_mask(self) -> None:
        # All actual secrets (API tokens, keys) must be masked.
        secret_masked = {
            ("letsencrypt-cloudflare", "api_token"),
            ("letsencrypt-route53", "secret_access_key"),
            ("letsencrypt-azure", "client_secret"),
        }
        for slug, key in secret_masked:
            spec = provider_by_slug(slug)
            self.assertIsNotNone(spec)
            inp = next((i for i in spec.required_inputs if i.key == key), None)
            self.assertIsNotNone(inp, msg=f"{slug}.{key} not found")
            self.assertTrue(inp.mask, msg=f"{slug}.{key} should be HIDDEN (mask=True)")

    def test_emails_are_not_masked(self) -> None:
        for slug in ("letsencrypt-cloudflare", "letsencrypt-route53",
                     "letsencrypt-azure", "letsencrypt-http01"):
            spec = provider_by_slug(slug)
            self.assertIsNotNone(spec)
            email = next((i for i in spec.required_inputs if i.key == "email"), None)
            self.assertIsNotNone(email)
            self.assertFalse(email.mask, msg=f"{slug}.email should be VISIBLE")
            self.assertFalse(email.secret, msg=f"{slug}.email shouldn't go to Vault")


class TestCollectCertManagerConfig(unittest.TestCase):
    def setUp(self) -> None:
        # Stub questionary in sys.modules so mock.patch can find the
        # attributes the wizard calls.
        if "questionary" not in sys.modules:
            m = types.ModuleType("questionary")
            m.select = lambda *a, **kw: None
            m.confirm = lambda *a, **kw: None
            m.password = lambda *a, **kw: None
            m.text = lambda *a, **kw: None
            sys.modules["questionary"] = m

    def _patch_wizard(self, answers, *, confirms=None):
        def _askable(value):
            m = mock.Mock()
            m.ask.return_value = value
            return m

        def _next_answer(*a, **kw):
            return next(answers)

        def _next_confirm(*a, **kw):
            return next(confirms) if confirms is not None else True

        return (
            mock.patch("cli.wizard.click.prompt", side_effect=_next_answer),
            mock.patch("cli.wizard.masked_input", side_effect=_next_answer),
            mock.patch("cli.wizard.click.confirm", side_effect=_next_confirm),
            mock.patch("questionary.select", side_effect=lambda *a, **kw: _askable(next(answers))),
        )

    def test_onprem_default_selfsigned(self) -> None:
        # Changed: on-prem default is now Let's Encrypt + Cloudflare
        # (not self-signed). The user accepts the default; provides
        # email + Cloudflare API token; no staging.
        answers = iter([
            "ops@fast2.dev",     # email
            "abcd1234efgh5678",  # api_token
        ])
        confirms = iter([True, False, True])  # default yes, staging no, wildcard yes
        patches = self._patch_wizard(answers, confirms=confirms)
        with patches[0], patches[1], patches[2], patches[3]:
            cfg = collect_cert_manager_config("self-managed", "acme", "fast2.dev")
        self.assertEqual(cfg["secrets_cert_provider"], "letsencrypt-cloudflare")
        self.assertEqual(cfg["secrets_cert_email"], "ops@fast2.dev")
        self.assertEqual(cfg["secrets_cert_api_token"], "abcd1234efgh5678")
        self.assertEqual(cfg["secrets_cert_staging"], "false")
        self.assertEqual(cfg["secrets_cert_wildcard"], "true")
        self.assertEqual(cfg["secrets_cert_san"], ["*.acme.fast2.dev", "acme.fast2.dev"])

    def test_gcp_default_google(self) -> None:
        # User accepts the Cloud DNS default; only the email is asked.
        answers = iter(["ops@fast2.dev"])
        confirms = iter([True, False, True])  # default yes, staging no, wildcard yes
        patches = self._patch_wizard(answers, confirms=confirms)
        with patches[0], patches[1], patches[2], patches[3]:
            cfg = collect_cert_manager_config("gcp", "acme", "fast2.dev")
        self.assertEqual(cfg["secrets_cert_provider"], "letsencrypt-google")
        self.assertEqual(cfg["secrets_cert_email"], "ops@fast2.dev")
        self.assertNotIn("secrets_cert_api_token", cfg)
        self.assertEqual(cfg["secrets_cert_staging"], "false")
        self.assertEqual(cfg["secrets_cert_wildcard"], "true")
        self.assertEqual(cfg["secrets_cert_san"], ["*.acme.fast2.dev", "acme.fast2.dev"])

    def test_gcp_dns_provider_forces_matching_issuer(self) -> None:
        # external-dns on Cloudflare locks the issuer to Cloudflare DNS-01.
        answers = iter(["ops@fast2.dev", "abcd1234efgh5678"])
        confirms = iter([False, True])  # staging no, wildcard yes
        patches = self._patch_wizard(answers, confirms=confirms)
        with patches[0], patches[1], patches[2], patches[3]:
            cfg = collect_cert_manager_config("gcp", "acme", "fast2.dev", dns_provider="cloudflare")
        self.assertEqual(cfg["secrets_cert_provider"], "letsencrypt-cloudflare")
        self.assertEqual(cfg["secrets_cert_api_token"], "abcd1234efgh5678")


if __name__ == "__main__":
    unittest.main()


def _cert_manager_module():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "deployers/services/infra_services/2.0_cert_manager.py"
    spec = importlib.util.spec_from_file_location("cert_manager_deployer_mod", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("provider,expected", [("selfsigned", True), ("letsencrypt-cloudflare", False)])
def test_self_managed_installs_the_csi_driver_for_selfsigned_certs(provider, expected):
    from unittest import mock
    module = _cert_manager_module()
    deployer = module.CertManager.__new__(module.CertManager)
    deployer.__dict__.update(
        cloud_provider="self-managed", cert_provider=provider, customer="acme", domain_name="example.com",
        namespace="cert-manager", chart_repo_name="jetstack", chart_repo="https://charts.jetstack.io",
        deployment_name="cert-manager", chart_name="jetstack/cert-manager", chart_version="v1",
        values_path="v.yaml", csi_driver_deployment_name="cert-manager-csi-driver",
        csi_driver_chart_name="jetstack/cert-manager-csi-driver", csi_driver_chart_version="v0.10.2",
        csi_driver_values_path="csi.yaml", deployment_environment="infrastructure", app_name="cert-manager",
        metadata_collector=mock.Mock(), state=None,
    )
    with mock.patch.object(deployer, "_publish_cert_secrets_to_vault", create=True), \
            mock.patch.object(deployer, "render_values_file", create=True), \
            mock.patch.object(deployer, "get_deployed_app_version", create=True, return_value="v1"), \
            mock.patch.object(deployer, "deploy_service", create=True) as deploy:
        deployer.run()
    names = [c.kwargs["deployment_name"] for c in deploy.call_args_list]
    assert ("cert-manager-csi-driver" in names) is expected


def test_selfsigned_creates_the_ca_issuer_the_charts_reference():
    import jinja2
    import yaml
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    source = (root / "charts/infra_services_charts/cert_manager/template_values_extra.yaml").read_text()
    rendered = yaml.safe_load(jinja2.Environment(
        undefined=jinja2.ChainableUndefined, autoescape=jinja2.select_autoescape(default_for_string=False, default=False),
    ).from_string(source).render(
        cert_provider="selfsigned", customer="acme", raw_namespace="cert-manager"))
    by = {(m["kind"], m["metadata"]["name"]): m for m in rendered["manifests"]}
    ca = by[("Certificate", "acme-root-ca")]
    assert ca["spec"]["isCA"] is True and ca["metadata"]["namespace"] == "cert-manager"
    assert ca["spec"]["issuerRef"]["name"] == "acme-selfsigned-issuer"
    assert by[("ClusterIssuer", "acme-ca-issuer")]["spec"]["ca"]["secretName"] == "acme-root-ca"
