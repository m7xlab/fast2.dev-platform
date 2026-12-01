"""
Cert-manager issuer catalog for the deployment wizard.

Single source of truth for every supported certificate issuer. The
wizard (``cli.wizard.collect_cert_manager_config``) consumes this to
render the right prompts, the secret-publishing step projects secrets
into Vault under the right keys, and the cert-manager deployer
configures the chart accordingly.

How the wizard talks to this
----------------------------
Each top-tier provider entry declares:

- :attr:`slug`          — chart-friendly identifier used in state.config
- :attr:`display_name`  — shown in the wizard
- :attr:`required_inputs` — ordered list of wizard fields
- :attr:`vault_secret_name` — Vault key the secret-publishing step
  writes into (relative to ``customer/<customer>/cert-manager``)
- :attr:`k8s_secret_keys` — mapping from ``required_inputs[].key`` to
  the K8s Secret data key that will be mounted as an env var
- :attr:`issuer_kind`    — cert-manager Issuer kind (ClusterIssuer or
  Issuer) and resource name
- :attr:`extra_solvers`  — extra DNS-01 / HTTP-01 solver config

Conventions
----------
- All providers in this catalog are considered "top-tier" — the ones
  the wizard offers in the alternatives list.
- The on-prem default is the "self-signed" issuer (no external
  dependency — works for localhost / dev / POC).
- For cloud-hosted domains (fast2.dev on Cloudflare in our case)
  "letsencrypt-cloudflare" is the production pick.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


# ---------------------------------------------------------------------------
# Provider input schema
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CertProviderInput:
    """One field the wizard collects for a provider.

    Same split as DnsProviderInput:
    - ``secret``: does it belong in Vault? (routing)
    - ``mask``:   should the user see asterisks while typing? (UX)
    """

    key: str
    prompt: str
    secret: bool = True
    mask: bool = False
    default: str | None = None
    validate_regex: str | None = None
    help_hint: str | None = None


# ---------------------------------------------------------------------------
# Provider record
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CertProvider:
    """One supported certificate issuer."""

    slug: str
    display_name: str
    required_inputs: tuple[CertProviderInput, ...]
    vault_secret_name: str
    k8s_secret_keys: dict[str, str]  # input.key -> K8s Secret data key
    issuer_kind: str  # "ClusterIssuer" or "Issuer"
    issuer_name: str  # K8s resource name
    # Solver overrides for cert-manager's ACME / Cloudflare / etc.
    # The deployer turns this into a section of the rendered Issuer
    # resource (or chart values). For self-signed it's empty.
    solvers: tuple[dict, ...] = ()
    note: str = ""


# ---------------------------------------------------------------------------
# Top-tier catalog
# ---------------------------------------------------------------------------

# ---------- Self-signed (default for on-prem / localhost) ------------------

SELF_SIGNED = CertProvider(
    slug="selfsigned",
    display_name="Self-signed (local CA)",
    required_inputs=(),
    vault_secret_name="cert-manager",
    k8s_secret_keys={},
    issuer_kind="ClusterIssuer",
    issuer_name="selfsigned-issuer",
    note="No external dependency. Works for localhost / POC / dev.",
)

# ---------- Let's Encrypt + Cloudflare DNS-01 (production pick) ------------

LETSENCRYPT_CLOUDFLARE = CertProvider(
    slug="letsencrypt-cloudflare",
    display_name="Let's Encrypt (Cloudflare DNS-01 challenge)",
    required_inputs=(
        CertProviderInput(
            key="email",
            prompt="Email for Let's Encrypt registration (used for expiry alerts):",
            secret=False,  # email is not a secret
            mask=False,
            validate_regex=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
        ),
        CertProviderInput(
            key="api_token",
            prompt="Cloudflare API token (Edit zone DNS, Zone:Read on the target zone):",
            secret=True,
            mask=True,
            validate_regex=r"^[A-Za-z0-9_\-]+$",
            help_hint="Create at https://dash.cloudflare.com/profile/api-tokens",
        ),
    ),
    vault_secret_name="cert-manager",
    # The Cloudflare API token is stored in the K8s Secret under
    # "cloudflare-api-token" and consumed by cert-manager as the
    # `apiToken` field of the dns01 solver.
    k8s_secret_keys={"api_token": "cloudflare-api-token"},
    issuer_kind="ClusterIssuer",
    issuer_name="letsencrypt-cloudflare",
    solvers=(),
    note="Production pick when your domain is on Cloudflare (DNS-01 challenge).",
)

# ---------- Let's Encrypt + Google Cloud DNS (GCP) --------------------------
# No credentials: cert-manager authenticates via GKE Workload Identity as
# the `cert-manager-k8s-sa@<project>` GCP SA (roles/dns.admin), created by
# terraform step 10-cert_manager_sa and annotated on the cert-manager
# K8s ServiceAccount by the chart.

LETSENCRYPT_GOOGLE = CertProvider(
    slug="letsencrypt-google",
    display_name="Let's Encrypt (Google Cloud DNS DNS-01 challenge)",
    required_inputs=(
        CertProviderInput(
            key="email",
            prompt="Email for Let's Encrypt registration (used for expiry alerts):",
            secret=False,
            mask=False,
            validate_regex=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
        ),
    ),
    vault_secret_name="cert-manager",
    k8s_secret_keys={},
    issuer_kind="ClusterIssuer",
    issuer_name="letsencrypt-google",
    note="Production pick on GCP when the domain zone is in Cloud DNS "
         "(Workload Identity, no API keys).",
)

# ---------- Let's Encrypt + Route53 (AWS) ----------------------------------

LETSENCRYPT_ROUTE53 = CertProvider(
    slug="letsencrypt-route53",
    display_name="Let's Encrypt (AWS Route 53 DNS-01 challenge)",
    required_inputs=(
        CertProviderInput(
            key="email",
            prompt="Email for Let's Encrypt registration:",
            secret=False,
            mask=False,
            validate_regex=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
        ),
        CertProviderInput(
            key="access_key_id",
            prompt="AWS_ACCESS_KEY_ID (with Route 53 + IAM permissions):",
            secret=True,
            mask=False,  # the ID isn't a secret per se
            validate_regex=r"^[A-Z0-9]+$",
        ),
        CertProviderInput(
            key="secret_access_key",
            prompt="AWS_SECRET_ACCESS_KEY:",
            secret=True,
            mask=True,
        ),
        CertProviderInput(
            key="region",
            prompt="AWS region (e.g. us-east-1):",
            secret=False,
            mask=False,
            default="us-east-1",
        ),
    ),
    vault_secret_name="cert-manager",
    k8s_secret_keys={
        "access_key_id": "aws-access-key-id",
        "secret_access_key": "aws-secret-access-key",
    },
    issuer_kind="ClusterIssuer",
    issuer_name="letsencrypt-route53",
    note="Use when the domain is on AWS Route 53.",
)

# ---------- Let's Encrypt + HTTP-01 (any domain reachable on port 80) --------

LETSENCRYPT_HTTP01 = CertProvider(
    slug="letsencrypt-http01",
    display_name="Let's Encrypt (HTTP-01 challenge)",
    required_inputs=(
        CertProviderInput(
            key="email",
            prompt="Email for Let's Encrypt registration:",
            secret=False,
            mask=False,
            validate_regex=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
        ),
    ),
    vault_secret_name="cert-manager",
    k8s_secret_keys={},
    issuer_kind="ClusterIssuer",
    issuer_name="letsencrypt-http01",
    note="Use when port 80 of the cluster is reachable from the internet.",
)

# ---------- Let's Encrypt + Azure DNS ---------------------------------------

LETSENCRYPT_AZURE = CertProvider(
    slug="letsencrypt-azure",
    display_name="Let's Encrypt (Azure DNS-01 challenge)",
    required_inputs=(
        CertProviderInput(
            key="email",
            prompt="Email for Let's Encrypt registration:",
            secret=False,
            mask=False,
            validate_regex=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
        ),
        CertProviderInput(
            key="client_id",
            prompt="Azure service principal client ID:",
            secret=False,
            mask=False,
            validate_regex=r"^[0-9a-f-]{36}$",
        ),
        CertProviderInput(
            key="client_secret",
            prompt="Azure service principal client secret:",
            secret=True,
            mask=True,
        ),
        CertProviderInput(
            key="subscription_id",
            prompt="Azure subscription ID:",
            secret=False,
            mask=False,
            validate_regex=r"^[0-9a-f-]{36}$",
        ),
        CertProviderInput(
            key="tenant_id",
            prompt="Azure tenant ID:",
            secret=False,
            mask=False,
            validate_regex=r"^[0-9a-f-]{36}$",
        ),
    ),
    vault_secret_name="cert-manager",
    k8s_secret_keys={
        "client_id": "azure-client-id",
        "client_secret": "azure-client-secret",
        "subscription_id": "azure-subscription-id",
        "tenant_id": "azure-tenant-id",
    },
    issuer_kind="ClusterIssuer",
    issuer_name="letsencrypt-azure",
    note="Use when the domain is on Azure DNS.",
)

# ---------- Let's Encrypt + PowerDNS (via cert-manager-webhook-pdns) ------
# Requires the cert-manager-webhook-pdns chart to be installed
# alongside cert-manager. Solver config flows through the webhook.

LETSENCRYPT_POWERDNS = CertProvider(
    slug="letsencrypt-pdns",
    display_name="Let's Encrypt (PowerDNS DNS-01 challenge)",
    required_inputs=(
        CertProviderInput(
            key="email",
            prompt="Email for Let's Encrypt registration:",
            secret=False,
            mask=False,
            validate_regex=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
        ),
        CertProviderInput(
            key="api_url",
            prompt="PowerDNS API URL (e.g. http://pdns-api.pdns.svc:8081):",
            secret=False,
            mask=False,
            validate_regex=r"^https?://.+$",
            help_hint="Internal cluster URL when pdns runs in-cluster, "
                      "or https://<host>:8081 for external.",
        ),
        CertProviderInput(
            key="api_key",
            prompt="PowerDNS API key (set in pdns.conf: api-key=...):",
            secret=True,
            mask=True,
        ),
    ),
    vault_secret_name="cert-manager",
    k8s_secret_keys={
        "api_url": "pdns-api-url",
        "api_key": "pdns-api-key",
    },
    issuer_kind="ClusterIssuer",
    issuer_name="letsencrypt-pdns",
    note="On-prem authoritative DNS. Requires cert-manager-webhook-pdns.",
)


# ---------------------------------------------------------------------------
# Per-cloud defaults
# ---------------------------------------------------------------------------

_PER_CLOUD_DEFAULT: dict[str, tuple[CertProvider, tuple[CertProvider, ...]]] = {
    # Production pick on GCP: Cloud DNS DNS-01 via Workload Identity.
    "gcp": (LETSENCRYPT_GOOGLE,
            (LETSENCRYPT_CLOUDFLARE, LETSENCRYPT_HTTP01, LETSENCRYPT_ROUTE53,
             LETSENCRYPT_AZURE, SELF_SIGNED)),
    "aws": (LETSENCRYPT_ROUTE53,
            (LETSENCRYPT_CLOUDFLARE, LETSENCRYPT_HTTP01, LETSENCRYPT_AZURE, SELF_SIGNED)),
    "azure": (LETSENCRYPT_AZURE,
              (LETSENCRYPT_CLOUDFLARE, LETSENCRYPT_ROUTE53, LETSENCRYPT_HTTP01, SELF_SIGNED)),
    # On-prem / localhost: Cloudflare DNS-01 is the default
    # (fast2.dev lives there). Alternatives include PowerDNS for
    # clusters where PowerDNS is authoritative for the domain.
    "self-managed": (LETSENCRYPT_CLOUDFLARE,
                     (SELF_SIGNED, LETSENCRYPT_POWERDNS, LETSENCRYPT_ROUTE53,
                      LETSENCRYPT_AZURE, LETSENCRYPT_HTTP01)),
}


def defaults_for_cloud(cloud_provider: str) -> tuple[CertProvider, tuple[CertProvider, ...]]:
    """Return the (default, alternatives) for the given cloud provider."""
    return _PER_CLOUD_DEFAULT.get(
        cloud_provider, _PER_CLOUD_DEFAULT["self-managed"]
    )


def provider_by_slug(slug: str) -> CertProvider | None:
    for p in ALL_PROVIDERS:
        if p.slug == slug:
            return p
    return None


# Flat list (de-duped; same slug may appear under different display
# names for cross-cloud alternatives).
ALL_PROVIDERS: tuple[CertProvider, ...] = (
    SELF_SIGNED,
    LETSENCRYPT_CLOUDFLARE,
    LETSENCRYPT_GOOGLE,
    LETSENCRYPT_ROUTE53,
    LETSENCRYPT_HTTP01,
    LETSENCRYPT_AZURE,
    LETSENCRYPT_POWERDNS,
)
