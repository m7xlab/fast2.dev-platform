#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tests for the DNS provider catalog and wizard.

Run with::

    cd platform
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import re
import unittest
from unittest import mock

from cli.dns_providers import (
    ALL_PROVIDERS,
    CLOUDFLARE,
    COREDNS,
    GOOGLE,
    NOOP,
    POWERDNS,
    ROUTE53_FROM_ANYWHERE,
    defaults_for_cloud,
    provider_by_slug,
)
from cli.wizard import collect_dns_config


class TestProviderCatalog(unittest.TestCase):
    """Every entry in the catalog must be well-formed."""

    def test_all_have_unique_slugs(self) -> None:
        # On-prem coredns shares slug "coredns" with nothing else; AWS
        # and Route53 From Anywhere share "aws" because both target
        # the same chart provider. We allow that.
        # What we forbid: two providers with the SAME slug AND the
        # SAME display_name (those would be duplicates).
        seen = set()
        for p in ALL_PROVIDERS:
            self.assertNotIn((p.slug, p.display_name), seen,
                             msg=f"duplicate {(p.slug, p.display_name)}")
            seen.add((p.slug, p.display_name))

    def test_all_have_vault_secret_name(self) -> None:
        for p in ALL_PROVIDERS:
            self.assertTrue(p.vault_secret_name,
                            msg=f"{p.slug} has no vault_secret_name")

    def test_required_inputs_match_k8s_env_vars(self) -> None:
        """Every required_input.key must have a matching k8s_env_vars entry."""
        for p in ALL_PROVIDERS:
            for inp in p.required_inputs:
                if inp.secret:
                    self.assertIn(
                        inp.key, p.k8s_env_vars,
                        msg=f"{p.slug}: secret input {inp.key!r} has no k8s_env_vars entry",
                    )
                # Non-secret inputs may be passed as extraArgs or be
                # implicit (e.g. zone defaults to domain_name); we only
                # require entries for secret inputs.

    def test_known_provider_lookup(self) -> None:
        self.assertEqual(provider_by_slug("cloudflare").display_name, "Cloudflare")
        self.assertEqual(provider_by_slug("pdns").display_name, "PowerDNS (Authoritative server, API)")
        self.assertIsNone(provider_by_slug("nonexistent"))

    def test_masking_split(self) -> None:
        """A URL/hostname/ID must NOT be masked; a secret token/key must BE.

        The split happened because the old `secret: bool` flag was
        overloaded — it both routed to Vault AND triggered
        questionary.password(). URLs and IDs ended up hidden. This
        test guards against that regression by checking each
        provider's inputs field-by-field.
        """
        # Inputs that must be visible (mask=False) — the user must be
        # able to read what they typed so they can spot typos.
        visible = {
            ("pdns", "api_url"),
            ("aws", "region"),
            ("aws", "access_key_id"),  # it's an ID, not the secret
            ("azure", "tenant_id"),
            ("azure", "client_id"),
            ("azure", "subscription_id"),
            ("azure", "resource_group"),
            ("coredns", "rfc2136_host"),
            ("coredns", "rfc2136_port"),
            ("coredns", "rfc2136_zone"),
            ("coredns", "tsig_keyname"),
            ("coredns", "tsig_algorithm"),
        }
        # Inputs that must be hidden (mask=True) — actual secrets.
        hidden = {
            ("pdns", "api_key"),
            ("aws", "secret_access_key"),
            ("azure", "client_secret"),
            ("coredns", "tsig_keysecret"),
        }
        by_key = {(p.slug, i.key): i for p in ALL_PROVIDERS for i in p.required_inputs}
        for slug, k in visible:
            inp = by_key.get((slug, k))
            self.assertIsNotNone(inp, msg=f"{slug}.{k} not found in catalog")
            self.assertFalse(inp.mask, msg=f"{slug}.{k} should be VISIBLE (mask=False)")
        for slug, k in hidden:
            inp = by_key.get((slug, k))
            self.assertIsNotNone(inp, msg=f"{slug}.{k} not found in catalog")
            self.assertTrue(inp.mask, msg=f"{slug}.{k} should be HIDDEN (mask=True)")
        # Cloudflare api_token must be hidden, zone_id must be visible.
        self.assertTrue(by_key[("cloudflare", "api_token")].mask)
        self.assertFalse(by_key[("cloudflare", "zone_id")].mask)

    def test_noop_has_no_inputs(self) -> None:
        self.assertEqual(NOOP.required_inputs, ())

    def test_corendns_default_algorithm(self) -> None:
        tsig = next(i for i in COREDNS.required_inputs if i.key == "tsig_algorithm")
        self.assertEqual(tsig.default, "hmac-sha256")
        self.assertTrue(re.match(tsig.default, "hmac-sha256"))


class TestCloudDefaults(unittest.TestCase):
    """Each cloud has a sensible default + non-empty alternatives list."""

    def test_gcp_default_is_google(self) -> None:
        default, alts = defaults_for_cloud("gcp")
        self.assertEqual(default.slug, "google")
        self.assertIn(CLOUDFLARE, alts)
        self.assertIn(POWERDNS, alts)

    def test_aws_default_is_aws(self) -> None:
        default, alts = defaults_for_cloud("aws")
        self.assertEqual(default.slug, "aws")
        self.assertIn(CLOUDFLARE, alts)
        self.assertIn(GOOGLE, alts)

    def test_azure_default_is_azure(self) -> None:
        default, alts = defaults_for_cloud("azure")
        self.assertEqual(default.slug, "azure")
        self.assertIn(CLOUDFLARE, alts)
        self.assertIn(POWERDNS, alts)

    def test_onprem_default_is_coredns(self) -> None:
        default, alts = defaults_for_cloud("self-managed")
        self.assertEqual(default.slug, "coredns")
        self.assertIn(POWERDNS, alts)
        self.assertIn(CLOUDFLARE, alts)

    def test_unknown_cloud_falls_back_to_onprem(self) -> None:
        default, _ = defaults_for_cloud("unknown-cloud")
        self.assertEqual(default.slug, "coredns")

    def test_corss_cloud_route53_offered(self) -> None:
        """Route53 from non-AWS must be available as an alternative for GCP / Azure."""
        for c in ("gcp", "azure"):
            _, alts = defaults_for_cloud(c)
            self.assertIn(ROUTE53_FROM_ANYWHERE, alts, msg=f"{c} should offer Route53")


class TestCollectDnsConfig(unittest.TestCase):
    """The wizard function returns well-formed output for every provider."""

    def setUp(self) -> None:
        # Make sure `questionary` is importable even if not installed —
        # the wizard's questionary.* calls would otherwise raise
        # ModuleNotFoundError. We register a stub module with the
        # attributes the wizard uses so mock.patch can find them.
        import sys
        import types
        if "questionary" not in sys.modules:
            m = types.ModuleType("questionary")
            m.select = lambda *a, **kw: None
            m.confirm = lambda *a, **kw: None
            m.password = lambda *a, **kw: None
            m.text = lambda *a, **kw: None
            sys.modules["questionary"] = m

    def _patch_wizard(self, answers, *, confirms=None):
        """Patch safe_input + questionary attrs.

        The wizard calls ``.ask()`` on questionary returns, so we
        return Mock objects whose ``.ask.return_value`` is the next
        canned answer.
        """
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

    def test_corendns_collects_all_six_inputs(self) -> None:
        # The "Is your K8s ready for CoreDNS?" prompt uses
        # questionary.confirm which our mock returns True for; it does
        # NOT consume from the answers iterator. Only the 6 required
        # inputs + zone + policy do.
        answers = iter([
            "10.0.0.10",     # rfc2136_host
            "53",            # rfc2136_port
            "mycompany.com", # rfc2136_zone
            "external-dns",  # tsig_keyname
            "supersecret",   # tsig_keysecret
            "hmac-sha256",   # tsig_algorithm
            "mycompany.com", # authoritative zone (default)
            "upsert-only",   # policy
        ])
        patches = self._patch_wizard(answers)
        with patches[0], patches[1], patches[2], patches[3]:
            cfg = collect_dns_config("self-managed", "acme", "mycompany.com")

        self.assertEqual(cfg["secrets_dns_provider"], "coredns")
        self.assertEqual(cfg["secrets_dns_rfc2136_host"], "10.0.0.10")
        self.assertEqual(cfg["secrets_dns_tsig_keysecret"], "supersecret")
        self.assertEqual(cfg["secrets_dns_zone"], "mycompany.com")
        self.assertEqual(cfg["secrets_dns_policy"], "upsert-only")

    def test_gcp_default_is_google(self) -> None:
        answers = iter([
            "mycompany.com", # authoritative zone
            "upsert-only",   # policy
        ])
        patches = self._patch_wizard(answers)
        with patches[0], patches[1], patches[2], patches[3]:
            cfg = collect_dns_config("gcp", "acme", "mycompany.com")
        self.assertEqual(cfg["secrets_dns_provider"], "google")

    def test_user_can_pick_alternative(self) -> None:
        answers = iter([
            "Cloudflare",    # select alternative (after GCP no)
            "abcd1234",      # api_token
            "",              # zone_id (blank)
            "mycompany.com", # authoritative zone
            "upsert-only",   # policy
        ])
        # Two confirm questions: "Use Google Cloud DNS?" (no) + proxied (no).
        confirms = iter([False, False])
        patches = self._patch_wizard(answers, confirms=confirms)
        with patches[0], patches[1], patches[2], patches[3]:
            cfg = collect_dns_config("gcp", "acme", "mycompany.com")
        self.assertEqual(cfg["secrets_dns_provider"], "cloudflare")
        self.assertEqual(cfg["secrets_dns_api_token"], "abcd1234")
        self.assertEqual(cfg["secrets_dns_extra_args"], [])
        self.assertFalse(cfg["secrets_dns_extra_args_present"])

    def test_cloudflare_proxied_appended_to_extra_args(self) -> None:
        answers = iter([
            "Cloudflare",    # alternative
            "abcd1234",      # api_token
            "",              # zone_id
            "mycompany.com", # zone
            "upsert-only",   # policy
        ])
        # Two confirms: "Use Google Cloud DNS?" no, then proxied yes.
        confirms = iter([False, True])
        patches = self._patch_wizard(answers, confirms=confirms)
        with patches[0], patches[1], patches[2], patches[3]:
            cfg = collect_dns_config("gcp", "acme", "mycompany.com")
        self.assertEqual(cfg["secrets_dns_provider"], "cloudflare")
        self.assertEqual(cfg["secrets_dns_extra_args"], ["--cloudflare-proxied"])
        self.assertTrue(cfg["secrets_dns_extra_args_present"])


if __name__ == "__main__":
    unittest.main()
