"""
DNS provider catalog for the deployment wizard.

Single source of truth for every supported DNS provider. The wizard
(``cli.wizard.collect_dns_config``) consumes this to render the right
prompts, the secret-publishing step projects secrets into Vault
under the right keys, and the ExternalDNS deployer sets the
``provider:`` + ``extraArgs:`` in the Helm chart values.

How the wizard talks to this
----------------------------
Each top-tier provider entry declares:

- :attr:`slug`  — the value of ``provider:`` in the external-dns Helm
  chart. Mapped 1-to-1 with the providers documented at
  https://github.com/kubernetes-sigs/external-dns/blob/master/docs/tutorials/.
- :attr:`required_inputs` — ordered list of wizard fields. Each
  field is described by a small dict that the prompt code looks up by
  key. Fields that hold credentials carry a ``secret: True`` flag so
  the prompt can warn the user that the value will be stored in Vault.
- :attr:`vault_secret_name` — the Vault key the secret-publishing step
  writes into (relative to ``customer/<customer>/``).
- :attr:`k8s_env_vars` — mapping from ``required_inputs[].key`` to the
  name of the env var the external-dns pod consumes (e.g.
  ``CF_API_TOKEN``).
- :attr:`extra_args` — provider-specific CLI flags for external-dns
  (e.g. ``--cloudflare-proxied``).

Conventions
-----------
- All providers in this catalog are considered "top-tier" (the ones
  the wizard will offer in the alternatives list).
- For multi-cloud deployments (e.g. Route53 from a GCP cluster) the
  same provider is offered twice — once as the native default for
  its own cloud, once as an alternative for other clouds.
- The on-prem default is

   - If the user already has CoreDNS running with rfc2136 enabled:
     :class:`DnsProvider` ``coredns``.
   - Otherwise: :class:`DnsProvider` ``powerdns`` (the most common
     internal PowerDNS + admin setup).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


# ---------------------------------------------------------------------------
# Provider input schema
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DnsProviderInput:
    """One field the wizard collects for a provider.

    Two orthogonal flags:

    - ``secret``  — does this value belong in Vault under
      ``secrets_dns_*``? Used for routing. Almost always True; only
      False for purely-informational fields (zone id, region, etc.)
      that the user might still want stored but that aren't credentials
      per se.

    - ``mask``    — should the user see asterisks while typing? Used
      only for shoulder-surfing protection. True ONLY for actual
      secrets (tokens, keys, passwords, client secrets, TSIG
      secrets). False for everything else — URLs, IDs, hostnames,
      regions, resource groups, algorithm names — so the user can
      read back what they typed and spot typos.
    """

    key: str  # short machine name (e.g. "api_token", "rfc2136_host")
    prompt: str  # the question printed to the user
    secret: bool = True  # default True: most DNS inputs are credentials
    mask: bool = False  # default False: don't hide URLs/IDs while typing
    default: str | None = None
    validate_regex: str | None = None  # optional pre-check
    help_hint: str | None = None  # printed after the prompt


# ---------------------------------------------------------------------------
# Provider record
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DnsProvider:
    """One supported DNS provider."""

    slug: str  # matches the external-dns ``provider:`` value
    display_name: str
    required_inputs: tuple[DnsProviderInput, ...]
    vault_secret_name: str  # key under customer/<customer>/
    k8s_env_vars: dict[str, str]  # input.key -> env var name
    extra_args: tuple[str, ...] = ()
    default_policy: str = "upsert-only"
    note: str = ""  # shown in the alternatives list


# ---------------------------------------------------------------------------
# Top-tier catalog
# ---------------------------------------------------------------------------

# ---------- Cloud-native (used as defaults) ----------------------------------

GOOGLE = DnsProvider(
    slug="google",
    display_name="Google Cloud DNS",
    required_inputs=(),  # uses GCP service account already in place
    vault_secret_name="external-dns",
    k8s_env_vars={},
    note="Native GCP. Uses the GKE service-account permissions.",
)

AWS = DnsProvider(
    slug="aws",
    display_name="AWS Route 53",
    required_inputs=(),  # uses IRSA / node IAM role by default
    vault_secret_name="external-dns",
    k8s_env_vars={},
    note="Native AWS. Uses IRSA on EKS, or passes static keys (see below).",
)

AZURE = DnsProvider(
    slug="azure",
    display_name="Azure DNS",
    required_inputs=(),
    vault_secret_name="external-dns",
    k8s_env_vars={},
    note="Native Azure. Uses AKS workload identity or a service-principal secret.",
)

# ---------- On-prem / cross-cloud top-tier -----------------------------------

CLOUDFLARE = DnsProvider(
    slug="cloudflare",
    display_name="Cloudflare",
    required_inputs=(
        DnsProviderInput(
            key="api_token",
            prompt="Cloudflare API token (Create at https://dash.cloudflare.com/profile/api-tokens):",
            secret=True,
            mask=True,
            validate_regex=r"^[A-Za-z0-9_\-]+$",
            help_hint="Needs Zone:DNS:Edit on the zone(s) you want external-dns to manage.",
        ),
        DnsProviderInput(
            key="zone_id",
            prompt="Optional Cloudflare Zone ID (leave blank to auto-discover from domain filters):",
            secret=False,
            mask=False,
            default="",
        ),
    ),
    vault_secret_name="external-dns",
    k8s_env_vars={"api_token": "CF_API_TOKEN"},
    extra_args=(),  # --cloudflare-proxied is asked separately
    note="Cross-cloud. The most popular provider globally.",
)

POWERDNS = DnsProvider(
    slug="pdns",
    display_name="PowerDNS (Authoritative server, API)",
    required_inputs=(
        DnsProviderInput(
            key="api_url",
            prompt="PowerDNS API URL (e.g. http://127.0.0.1:8081):",
            secret=True,
            mask=False,  # URL is a credential but not shoulder-surfing sensitive
            validate_regex=r"^https?://.+$",
        ),
        DnsProviderInput(
            key="api_key",
            prompt="PowerDNS API key (set in pdns.conf: api-key=...):",
            secret=True,
            mask=True,   # the actual secret
        ),
    ),
    vault_secret_name="external-dns",
    k8s_env_vars={"api_url": "EXTERNAL_DNS_PDNS_SERVER", "api_key": "EXTERNAL_DNS_PDNS_API_KEY"},
    note="Top on-prem option. Needs the API enabled in pdns.conf.",
)

COREDNS = DnsProvider(
    slug="coredns",
    display_name="CoreDNS (RFC 2136 + TSIG)",
    required_inputs=(
        DnsProviderInput(
            key="rfc2136_host",
            prompt="CoreDNS RFC 2136 host (e.g. 10.0.0.10):",
            secret=False,
            mask=False,
            validate_regex=r"^\d{1,3}(\.\d{1,3}){3}$",
        ),
        DnsProviderInput(
            key="rfc2136_port",
            prompt="CoreDNS RFC 2136 port:",
            secret=False,
            mask=False,
            default="53",
            validate_regex=r"^\d{1,5}$",
        ),
        DnsProviderInput(
            key="rfc2136_zone",
            prompt="Authoritative zone (e.g. mycompany.com):",
            secret=False,
            mask=False,
        ),
        DnsProviderInput(
            key="tsig_keyname",
            prompt="TSIG key name (e.g. external-dns):",
            secret=False,
            mask=False,
            default="external-dns",
        ),
        DnsProviderInput(
            key="tsig_keysecret",
            prompt="TSIG shared secret:",
            secret=True,
            mask=True,
        ),
        DnsProviderInput(
            key="tsig_algorithm",
            prompt="TSIG algorithm:",
            secret=False,
            mask=False,
            default="hmac-sha256",
            validate_regex=r"^hmac-sha(256|512|1)$",
        ),
    ),
    vault_secret_name="external-dns",
    k8s_env_vars={
        "rfc2136_host": "RFC2136_HOST",
        "rfc2136_port": "RFC2136_PORT",
        "rfc2136_zone": "RFC2136_ZONE",
        "tsig_keyname": "RFC2136_TSIG_KEYNAME",
        "tsig_keysecret": "RFC2136_TSIG_KEYSECRET",
        "tsig_algorithm": "RFC2136_TSIG_ALGORITHM",
    },
    note="On-prem default. Requires CoreDNS running with the rfc2136 plugin and TSIG.",
)

# Use the same provider object so user can pick "Route53" from any cloud
ROUTE53_FROM_ANYWHERE = DnsProvider(
    slug="aws",
    display_name="AWS Route 53 (from another cloud)",
    required_inputs=(
        DnsProviderInput(
            key="access_key_id",
            prompt="AWS_ACCESS_KEY_ID:",
            secret=True,
            mask=False,  # it's an ID, not the secret itself
            validate_regex=r"^[A-Z0-9]+$",
        ),
        DnsProviderInput(
            key="secret_access_key",
            prompt="AWS_SECRET_ACCESS_KEY:",
            secret=True,
            mask=True,
        ),
        DnsProviderInput(
            key="region",
            prompt="AWS region (e.g. us-east-1):",
            secret=False,
            mask=False,
            default="us-east-1",
        ),
    ),
    vault_secret_name="external-dns",
    k8s_env_vars={
        "access_key_id": "EXTERNAL_DNS_AWS_ACCESS_KEY_ID",
        "secret_access_key": "EXTERNAL_DNS_AWS_SECRET_ACCESS_KEY",
        "region": "EXTERNAL_DNS_AWS_REGION",
    },
    note="Use static keys when the cluster is NOT on AWS.",
)

AZURE_DNS_FROM_ANYWHERE = DnsProvider(
    slug="azure",
    display_name="Azure DNS (from another cloud)",
    required_inputs=(
        DnsProviderInput(
            key="tenant_id",
            prompt="Azure tenant ID:",
            secret=False,
            mask=False,
            validate_regex=r"^[0-9a-f-]{36}$",
        ),
        DnsProviderInput(
            key="client_id",
            prompt="Azure client (app) ID:",
            secret=False,
            mask=False,
            validate_regex=r"^[0-9a-f-]{36}$",
        ),
        DnsProviderInput(
            key="client_secret",
            prompt="Azure client secret:",
            secret=True,
            mask=True,
        ),
        DnsProviderInput(
            key="subscription_id",
            prompt="Azure subscription ID:",
            secret=False,
            mask=False,
            validate_regex=r"^[0-9a-f-]{36}$",
        ),
        DnsProviderInput(
            key="resource_group",
            prompt="Azure resource group containing the DNS zone:",
            secret=False,
            mask=False,
        ),
    ),
    vault_secret_name="external-dns",
    k8s_env_vars={
        "tenant_id": "EXTERNAL_DNS_AZURE_TENANT_ID",
        "client_id": "EXTERNAL_DNS_AZURE_CLIENT_ID",
        "client_secret": "EXTERNAL_DNS_AZURE_CLIENT_SECRET",
        "subscription_id": "EXTERNAL_DNS_AZURE_SUBSCRIPTION_ID",
        "resource_group": "EXTERNAL_DNS_AZURE_RESOURCE_GROUP",
    },
    note="Use a service principal when the cluster is NOT on Azure.",
)

# ---------- No-op / staging -------------------------------------------------

NOOP = DnsProvider(
    slug="none",
    display_name="No-DNS (deploy but don't write records)",
    required_inputs=(),
    vault_secret_name="external-dns",
    k8s_env_vars={},
    note="Useful for staging / dev — chart is installed but writes nothing.",
)


# ---------------------------------------------------------------------------
# Per-cloud defaults
# ---------------------------------------------------------------------------

# Each cloud maps to (default_provider, alternatives_in_priority_order).
# The wizard asks "use X? [Y/n]" first; if user says no, the alternatives
# are shown in priority order.
_PER_CLOUD_DEFAULT: dict[str, tuple[DnsProvider, tuple[DnsProvider, ...]]] = {
    # GCP → default Google Cloud DNS; alternatives in order of popularity
    "gcp": (
        GOOGLE,
        (CLOUDFLARE, ROUTE53_FROM_ANYWHERE, AZURE_DNS_FROM_ANYWHERE, POWERDNS, COREDNS, NOOP),
    ),
    # AWS → default Route 53 (IRSA); alternatives
    "aws": (
        AWS,
        (CLOUDFLARE, GOOGLE, AZURE_DNS_FROM_ANYWHERE, POWERDNS, NOOP),
    ),
    # Azure → default Azure DNS; alternatives
    "azure": (
        AZURE,
        (CLOUDFLARE, ROUTE53_FROM_ANYWHERE, GOOGLE, POWERDNS, COREDNS, NOOP),
    ),
    # On-prem → CoreDNS first, but only if the user confirms K8s is
    # ready. If not, fall back to PowerDNS as the next default.
    "self-managed": (
        COREDNS,
        (POWERDNS, CLOUDFLARE, ROUTE53_FROM_ANYWHERE, AZURE_DNS_FROM_ANYWHERE, GOOGLE, NOOP),
    ),
}


def defaults_for_cloud(cloud_provider: str) -> tuple[DnsProvider, tuple[DnsProvider, ...]]:
    """Return the (default, alternatives) for the given cloud provider.

    Falls back to the on-prem defaults for unknown cloud values.
    """
    return _PER_CLOUD_DEFAULT.get(
        cloud_provider, _PER_CLOUD_DEFAULT["self-managed"]
    )


def provider_by_slug(slug: str) -> DnsProvider | None:
    """Look up a provider by its slug (used by the config loader)."""
    for p in ALL_PROVIDERS:
        if p.slug == slug:
            return p
    return None


# Flat list of every provider offered in the wizard (de-duped; same
# ``slug`` may appear twice — once as a native default, once as a
# cross-cloud alternative, with different input schemas).
ALL_PROVIDERS: tuple[DnsProvider, ...] = (
    GOOGLE,
    AWS,
    AZURE,
    CLOUDFLARE,
    ROUTE53_FROM_ANYWHERE,
    AZURE_DNS_FROM_ANYWHERE,
    POWERDNS,
    COREDNS,
    NOOP,
)
