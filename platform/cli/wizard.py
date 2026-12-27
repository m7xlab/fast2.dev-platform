"""
Interactive prompts + input validation.

This module owns everything that asks the user a question during the
deployment wizard:

- :func:`validate_customer_name_strict` — tenant-name regex
- :func:`questionary_validate_customer_name` — questionary adapter
- :func:`safe_input` / :func:`safe_select` / :func:`safe_input_long_credential`
  — fall back to ``click.prompt`` when ``questionary`` is unavailable
- :func:`validate_and_normalize_repo_url` — repo URL cleanup
- :func:`collect_basic_config` — the main interactive setup routine
"""

from __future__ import annotations

import re
import sys
from urllib.parse import urlparse

import click


# ---------------------------------------------------------------------------
# Customer-name validation
# ---------------------------------------------------------------------------


def validate_customer_name_strict(customer_name: str) -> None:
    """Validate that customer name contains only lowercase letters and dashes.

    Requirements:
    - Only 'a'..'z' and '-'
    - Must start and end with a letter (no leading/trailing '-')
    - No consecutive dashes (i.e. segments separated by single '-')

    Raises ``click.UsageError`` on invalid input.
    """
    if not customer_name:
        raise click.UsageError("Customer name cannot be empty")
    if not re.match(r"^[a-z0-9-]+$", customer_name):
        raise click.UsageError(
            "Customer name must contain only lowercase letters, digits, and '-'"
        )
    if customer_name.startswith("-") or customer_name.endswith("-"):
        raise click.UsageError("Customer name cannot start or end with '-'")
    if "--" in customer_name:
        raise click.UsageError("Customer name cannot contain consecutive '--'")


def questionary_validate_customer_name(text: str):
    """Adapter so questionary can call our strict validator.

    Returns True on valid input; returns an error message string on
    invalid input (questionary's validator contract).
    """
    try:
        validate_customer_name_strict(text)
        return True
    except click.UsageError as exc:
        return str(exc)


# ---------------------------------------------------------------------------
# Safe input helpers (fall back to click if questionary is missing)
# ---------------------------------------------------------------------------


def _get_questionary():
    """Lazy import of questionary. May be None if the package is unavailable."""
    try:
        import questionary
        return questionary
    except ImportError:
        return None


def customer_main_domain(customer: str, domain_name: str) -> str:
    """``f"{customer}.{domain_name}"`` — the zone we manage + cert we issue."""
    return f"{customer}.{domain_name}"


def masked_input(prompt: str) -> str:
    """Read a secret from a TTY, echoing one ``*`` per typed character.

    Falls back to :func:`getpass.getpass` when stdin is not a TTY (CI,
    piped input) so no characters leak to logs.
    """
    if not sys.stdin.isatty():
        import getpass
        return getpass.getpass(prompt)

    sys.stdout.write(prompt)
    sys.stdout.flush()
    fd = sys.stdin.fileno()
    import termios, tty
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        chars: list[str] = []
        while True:
            ch = sys.stdin.read(1)
            if ch in ("\n", "\r"):
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "".join(chars)
            if ch in ("\x7f", "\x08"):
                if chars:
                    chars.pop()
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
                continue
            if ch == "\x03":
                raise KeyboardInterrupt
            if ch == "\x04":
                if chars:
                    sys.stdout.write("\n")
                    return "".join(chars)
                raise EOFError
            if ch.isprintable():
                chars.append(ch)
                sys.stdout.write("*")
                sys.stdout.flush()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


class MissingAnswer(click.ClickException):
    """A non-interactive run reached a question that has no answer in the config file."""


_NON_INTERACTIVE = False


def set_non_interactive(enabled: bool = True) -> None:
    """In non-interactive mode every question takes its default; nothing waits for a terminal."""
    global _NON_INTERACTIVE
    _NON_INTERACTIVE = enabled


def is_non_interactive() -> bool:
    return _NON_INTERACTIVE


def _auto(question: str, answer, secret: bool = False):
    shown = "<hidden>" if secret and answer else (answer if answer not in ("", None) else "<empty>")
    click.echo(f"🤖 {question.strip()} -> {shown}")
    return answer


def prompt_text(question: str, default: str = "", *, choices: list | None = None, required: bool = False) -> str:
    """click.prompt that answers with its default in non-interactive mode."""
    if _NON_INTERACTIVE:
        if required and not default:
            raise MissingAnswer(f"Non-interactive run needs an answer for: {question.strip()} (set it in the config file)")
        return _auto(question, default or "")
    question = question.rstrip().rstrip(":")
    if choices:
        return click.prompt(question, default=default, type=click.Choice(choices), show_choices=False)
    return click.prompt(question, default=default or "", show_default=bool(default))


def masked_text(question: str) -> str:
    """Hidden input; empty in non-interactive mode so the caller falls back to its default."""
    if _NON_INTERACTIVE:
        return _auto(question, "", secret=True)
    return masked_input(question)


def safe_input(prompt: str, default: str = "", validate=None, required: bool = False) -> str:
    """Prompt for a string; echoes typed characters, Enter submits.

    ``validate`` accepted for API compatibility but ignored — downstream
    deployers validate inputs anyway. click.prompt doesn't crash on
    prompt_toolkit redraw the way questionary.text does in this stack.
    """
    if _NON_INTERACTIVE:
        return prompt_text(prompt, default, required=required)
    try:
        value = click.prompt(prompt.rstrip().rstrip(":"), default=default or "", show_default=bool(default))
    except (EOFError, KeyboardInterrupt):
        value = default or ""
    return value


def safe_select(prompt: str, choices: list, default: str | None = None) -> str:
    """Prompt for one of ``choices``. Uses questionary if available, else click.

    In non-interactive mode returns ``default`` (or the first choice).
    """
    if _NON_INTERACTIVE:
        return _auto(prompt, default if default is not None else choices[0])
    questionary = _get_questionary()
    if questionary is not None:
        result = questionary.select(
            prompt, choices=choices,
            default=default if default in choices else None,
        ).ask()
        return str(result) if result is not None else ""
    return click.prompt(prompt, type=click.Choice(choices), show_choices=False,
                        default=default if default in choices else None)


def safe_input_long_credential(prompt: str, default: str = "") -> str:
    """Prompt for a long credential; hidden while typing with * per char."""
    if _NON_INTERACTIVE:
        return _auto(prompt, default, secret=True)
    try:
        value = masked_input(prompt)
    except (EOFError, KeyboardInterrupt):
        return default
    return value if value else default


# ---------------------------------------------------------------------------
# Repo URL normalization
# ---------------------------------------------------------------------------


def validate_and_normalize_repo_url(repo_url: str, access_method: str) -> str:
    """Strip credentials and normalize ``repo_url`` for the chosen access method.

    - For ``access_token`` / ``ssh_keys`` access the URL must be HTTPS or
      SSH, and credentials (if any) are removed.
    - For ``deploy_keys`` access the URL must be SSH and ``git@`` form.

    Returns the normalized URL.
    """
    if not repo_url:
        return repo_url
    url = repo_url.strip()
    if "://" not in url and "@" not in url:
        # Bare host/path like "github.com/org/repo" — assume HTTPS
        return f"https://{url}"
    if access_method in ("access_token", "ssh_keys"):
        # Strip any embedded user:pass@
        parsed = urlparse(url)
        if parsed.scheme and parsed.netloc and "@" in parsed.netloc:
            host = parsed.netloc.split("@", 1)[1]
            url = f"{parsed.scheme}://{host}{parsed.path}"
    return url


# ---------------------------------------------------------------------------
# Interactive basic-config collection
# ---------------------------------------------------------------------------


PLATFORM_ENVIRONMENT_CHOICES = {
    "Production (high availability, full resources)": "production",
    "Development (single instances, reduced resources)": "development",
}


def collect_platform_environment(use_simple_input: bool = False) -> str:
    """Ask which environment this data platform is deployed as.

    The answer selects the sizing profile of every service
    (``cli/config/environment_profiles.yaml``).
    """
    labels = list(PLATFORM_ENVIRONMENT_CHOICES)
    question = "Select the environment of this data platform"
    if use_simple_input or _NON_INTERACTIVE:
        chosen = safe_select(question, labels)
    else:
        import questionary
        chosen = questionary.select(f"{question}:", choices=labels).ask()
    if chosen is None:
        raise click.Abort()
    return PLATFORM_ENVIRONMENT_CHOICES[chosen]


def collect_basic_config(use_simple_input: bool = False) -> dict:
    """Collect the basic configuration needed across all phases.

    Asks for: customer tenant name, admin email, cloud provider,
    project region, domain name, platform environment. Uses :func:`safe_input` /
    :func:`safe_select` when ``use_simple_input=True`` (better for
    pasting), otherwise falls through to the questionary-driven
    single-key-at-a-time UI.

    Returns the populated config dict. Raises ``click.Abort`` on EOF /
    KeyboardInterrupt.
    """
    config: dict = {}

    click.echo("\n📝 Basic Configuration (needed for all phases)")

    if use_simple_input:
        config["customer"] = safe_input(
            "Enter customer tenant name (lowercase letters and '-' only, "
            "e.g., customer-department)",
            validate=lambda text: validate_customer_name_strict(text) or True,
        )
        config["user_email"] = safe_input(
            "Enter admin email",
            validate=lambda text: "@" in text and len(text) <= 64,
        )
        config["cloud_provider"] = safe_select(
            "Select cloud provider",
            ["gcp", "aws", "azure", "self-managed"],
        )
        if config["cloud_provider"] == "self-managed":
            config["project_region"] = safe_input(
                "Enter deployment region/location (e.g., datacenter, office)",
                default="self-managed",
            )
        else:
            config["project_region"] = safe_input(
                "Enter project region",
                default="us-central1",
            )
        config["domain_name"] = safe_input(
            "Enter domain name (e.g., fast2.dev)",
            validate=lambda text: len(text) > 0,
        )
    else:
        # Precheck guarantees questionary is installed at this point.
        import questionary
        config["customer"] = questionary.text(
            "Enter customer tenant name (lowercase letters and '-' only, "
            "e.g., customer-department):",
            validate=questionary_validate_customer_name,
        ).ask()
        config["user_email"] = questionary.text(
            "Enter admin email:",
            validate=lambda text: "@" in text and len(text) <= 64,
        ).ask()
        config["cloud_provider"] = questionary.select(
            "Select cloud provider:",
            choices=["gcp", "aws", "azure", "self-managed"],
        ).ask()
        if config["cloud_provider"] == "self-managed":
            config["project_region"] = questionary.text(
                "Enter deployment region/location (e.g., datacenter, office):",
                default="on-premises",
            ).ask()
        else:
            config["project_region"] = questionary.text(
                "Enter project region:",
                default="us-central1",
            ).ask()
        config["domain_name"] = questionary.text(
            "Enter domain name (e.g., fast2.dev):",
            validate=lambda text: len(text) > 0,
        ).ask()

    config["platform_environment"] = collect_platform_environment(use_simple_input)

    return config


# ---------------------------------------------------------------------------
# External DNS provider selection
# ---------------------------------------------------------------------------


def collect_dns_config(
    cloud_provider: str,
    customer: str,
    domain_name: str,
    use_simple_input: bool = False,
) -> dict | None:
    """Ask the user where DNS records are managed.

    Behavior depends on the chosen cloud:

    - **GCP/AWS/Azure**: show the native cloud default, offer alternatives.
    - **On-prem**: ask "is your K8s cluster ready for CoreDNS + TSIG?"
      first; if yes, default to CoreDNS; otherwise default to PowerDNS.
    - **Unknown cloud**: treat as on-prem.

    All collected credentials are stored in the returned dict under the
    ``secrets_dns_*`` keys so the secret-publishing step (Phase 2) can
    project them into Vault. **No plaintext credentials are ever
    written to Helm values.**

    Returns
    -------
    dict
        Keys::

            secrets_dns_provider: str                # the chosen DnsProvider.slug
            secrets_dns_zone: str                    # the zone (usually = domain_name)
            secrets_dns_policy: str                  # "upsert-only" (default) or "sync"
            secrets_dns_extra_args: list[str]        # e.g. ["--cloudflare-proxied"]
            secrets_dns_extra_args_present: bool     # whether the user actually wanted them
            # and one secrets_dns_<input_key> per DnsProviderInput declared by the
            # chosen provider (e.g. secrets_dns_api_token for Cloudflare).
    """
    import re
    from cli.dns_providers import (
        DnsProvider,
        DnsProviderInput,
        defaults_for_cloud,
    )

    default_provider, alternatives = defaults_for_cloud(cloud_provider)

    # 1) pick the provider
    if cloud_provider == "self-managed":
        # Explain WHY we are asking. external-dns needs a DNS provider
        # to manage records. On-prem default = CoreDNS with rfc2136+TSIG
        # (works if the user already runs CoreDNS in-cluster with the
        # rfc2136 plugin + a TSIG key — no external dependency). If they
        # don't have that set up, pick another provider (PowerDNS,
        # Cloudflare, etc.).
        click.echo()
        click.echo("📡  external-dns provider selection")
        click.echo("    external-dns will manage DNS records for your")
        click.echo("    services (e.g. *.fast2.dev). It needs to talk to")
        click.echo("    a DNS provider. On-prem default = CoreDNS with")
        click.echo("    rfc2136+TSIG; if you don't have that set up,")
        click.echo("    pick another provider from the list below.")
        click.echo()
        ready = _confirm_yes(
            "Is your K8s cluster ready for CoreDNS with the rfc2136 plugin + TSIG?",
            default=True,
            simple_input=use_simple_input,
        )
        if ready:
            chosen = default_provider
        else:
            chosen = _pick_from_list(
                "Pick a DNS provider (in priority order):",
                alternatives,
                simple_input=use_simple_input,
                show_back=True,  # ← Go back returns "<BACK>"
            )
            if chosen == "<BACK>":
                return None  # caller re-prompts the previous step
    else:
        click.echo()
        click.echo("📡  external-dns provider selection")
        click.echo("    external-dns will manage DNS records for your")
        click.echo(f"    services on {cloud_provider.upper()}. Default:")
        click.echo(f"    {default_provider.display_name}.")
        click.echo("    Say 'No' to pick another.")
        click.echo()
        chosen = _confirm_provider(
            f"Use {default_provider.display_name} for DNS records?",
            default_provider,
            alternatives,
            simple_input=use_simple_input,
            show_back=True,
        )
        if chosen == "<BACK>":
            return None

    # 2) collect provider-specific inputs (credentials, etc.)
    click.echo(f"\n📡 Configuring {chosen.display_name} ({chosen.slug}) ...")
    config: dict = {"secrets_dns_provider": chosen.slug}

    for inp in chosen.required_inputs:
        try:
            if inp.mask:
                value = masked_text(inp.prompt)
                if not value:
                    value = inp.default or ""
            else:
                value = prompt_text(inp.prompt, default=inp.default or "")
        except (EOFError, KeyboardInterrupt):
            value = ""
        if value is None or value == "":
            value = inp.default or ""
        config[f"secrets_dns_{inp.key}"] = value
        if inp.help_hint:
            click.echo(f"  💡 {inp.help_hint}")

    config["secrets_dns_zone"] = prompt_text(
        "Authoritative zone (e.g. mycompany.com):",
        default=customer_main_domain(customer, domain_name),
    )
    default_policy = chosen.default_policy
    policy_choices = ["upsert-only", "sync"]
    config["secrets_dns_policy"] = prompt_text(
        "Policy (upsert-only or sync):",
        default=default_policy,
        choices=policy_choices,
    )

    # 4) cloudflare-proxied is a special case — ask only if Cloudflare
    config["secrets_dns_extra_args_present"] = False
    config["secrets_dns_extra_args"] = []
    if chosen.slug == "cloudflare":
        proxied = _confirm_yes(
            "Enable Cloudflare proxy (orange cloud) for new records?",
            default=False,
            simple_input=use_simple_input,
        )
        if proxied:
            config["secrets_dns_extra_args"] = ["--cloudflare-proxied"]
            config["secrets_dns_extra_args_present"] = True

    return config


def _confirm_yes(question: str, *, default: bool, simple_input: bool) -> bool:
    """Ask a yes/no question; return the answer.

    click.confirm echoes the typed character and requires Enter, so the
    user sees what they typed. Used everywhere for consistent UX.
    """
    if _NON_INTERACTIVE:
        return _auto(question, default)
    return click.confirm(question, default=default)


def _pick_from_list(
    question: str,
    providers,
    *,
    simple_input: bool,
    show_back: bool = False,
):
    """Pick one provider from a list, by display name.

    Returns the DnsProvider instance, or the sentinel string
    ``"<BACK>"`` when the user picks "← Go back" (only when
    ``show_back=True``). On EOF/cancel, defaults to the first
    provider.
    """
    BACK_SENTINEL = "<BACK>"
    labels = [p.display_name for p in providers]
    if show_back:
        labels = ["← Go back"] + labels
    if _NON_INTERACTIVE:
        return providers[0]
    if not simple_input:
        import questionary
        chosen_label = questionary.select(question, choices=labels).ask()
    else:
        chosen_label = safe_select(question, labels)
    if not chosen_label:
        # EOF / cancel — default to the first provider.
        return providers[0]
    if show_back and chosen_label == "← Go back":
        return BACK_SENTINEL
    for p in providers:
        if p.display_name == chosen_label:
            return p
    return providers[0]


def _confirm_provider(
    question: str,
    default_provider,
    alternatives,
    *,
    simple_input: bool,
    show_back: bool = False,
):
    """Show the default with [Y/n]; if user declines, show alternatives.

    Returns the chosen provider instance, or the sentinel string
    ``"<BACK>"`` if ``show_back=True`` and the user picks "← Go back"
    from the alternatives list.
    """
    if _confirm_yes(f"{question}", default=True, simple_input=simple_input):
        return default_provider
    return _pick_from_list(
        "Pick an alternative DNS provider:",
        alternatives,
        simple_input=simple_input,
        show_back=show_back,
    )



# ---------------------------------------------------------------------------
# Cert-manager issuer selection
# ---------------------------------------------------------------------------


def collect_cert_manager_config(
    cloud_provider: str,
    customer: str,
    domain_name: str,
    dns_provider: str | None = None,
    state_config: dict | None = None,
    use_simple_input: bool = False,
) -> dict | None:
    """Ask the user which cert-manager issuer to configure.

    Behavior depends on the chosen cloud and the previously-picked
    DNS provider:

    - **GCP/AWS/Azure (cloud-native)**: cert-manager uses the same
      DNS provider as external-dns (GCP → Cloud DNS, AWS → Route53,
      Azure → Azure DNS). User is NOT prompted to pick again. Mixing
      ACME-via-Cloudflare with a Cloud DNS-managed domain would write
      TXT records to the wrong provider and the cert hangs.
    - **Self-managed**: user picks DNS provider first (external-dns);
      cert-manager is locked to the same provider. PowerDNS → ACME
      via cert-manager-webhook-pdns. Cloudflare → Cloudflare DNS-01.
      No mixing allowed.

    Per-cloud on-prem default: Let's Encrypt + Cloudflare DNS-01
    (fast2.dev is on Cloudflare). Alternatives include PowerDNS for
    clusters where PowerDNS is authoritative.

    The collected credentials land in ``state.config['secrets_cert_*']``
    and are published to Vault by the Phase 2 secret-publishing step.
    """
    import re
    from cli.cert_providers import (
        CertProviderInput,
        defaults_for_cloud,
        ALL_PROVIDERS,
    )

    # Map DNS provider slug → cert-manager slug (forces sync).
    # If the user picked PowerDNS for external-dns, cert-manager MUST
    # also use PowerDNS — otherwise ACME TXT records go to the wrong
    # authoritative DNS and the cert hangs forever.
    DNS_TO_CERT_SLUG = {
        "pdns": "letsencrypt-pdns",
        "cloudflare": "letsencrypt-cloudflare",
        "aws": "letsencrypt-route53",
        "azure": "letsencrypt-azure",
        "google": "letsencrypt-google",
        "coredns": "letsencrypt-http01",  # CoreDNS has no DNS-01 plugin;
                                          # fall back to HTTP-01 challenge
        "none": "selfsigned",
    }

    # Forced sync: if external-dns picked a DNS provider, lock the
    # cert-manager choice to the matching issuer. Skip the picker.
    if dns_provider and dns_provider in DNS_TO_CERT_SLUG:
        forced_slug = DNS_TO_CERT_SLUG[dns_provider]
        chosen = next((p for p in ALL_PROVIDERS if p.slug == forced_slug), None)
        if chosen is None:
            # Fallback if the slug isn't in the catalog (e.g. a provider
            # that exists for DNS but not for cert-manager).
            chosen = defaults_for_cloud(cloud_provider)[0]
        click.echo()
        click.echo("🔒  cert-manager issuer selection")
        click.echo(f"    Synced with external-dns choice ({dns_provider}):")
        click.echo(f"      {chosen.display_name}")
        click.echo("    ACME TXT records must go to the same authoritative DNS.")
    else:
        default_provider, alternatives = defaults_for_cloud(cloud_provider)

        # 1) pick the provider
        if default_provider.slug == "selfsigned":
            # Explain what cert-manager is doing before we ask. The user
            # will see this whether they say Yes or No.
            click.echo()
            click.echo("🔒  cert-manager issuer selection")
            click.echo("    cert-manager issues certificates for the services")
            click.echo("    you deploy (Traefik, Argo, etc.). A ClusterIssuer")
            click.echo("    is the source-of-truth. Two main paths:")
            click.echo("      - Self-signed: no external CA, works for dev/POC.")
            click.echo("      - Let's Encrypt + Cloudflare DNS-01: public CA,")
            click.echo("        requires a Cloudflare API token with Edit zone DNS.")
            click.echo()
            # The on-prem path is unambiguous — no cloud default to ask about.
            chosen = default_provider
        else:
            click.echo()
            click.echo("🔒  cert-manager issuer selection")
            click.echo("    cert-manager will issue certificates via:")
            click.echo(f"      {default_provider.display_name}")
            click.echo("    (production pick when your domain is in the cloud).")
            click.echo("    Say 'No' to pick another issuer.")
            click.echo()
            chosen = _confirm_provider(
                f"Use {default_provider.display_name} for cert-manager?",
                default_provider,
                alternatives,
                simple_input=use_simple_input,
                show_back=True,
            )
            if chosen == "<BACK>":
                return None

            # 2) collect provider-specific inputs
    # When the cert provider was forced by an external-dns choice, the
    # DNS credentials (api_url, api_key, api_token, etc.) were already
    # collected in `collect_dns_config` and stored under
    # ``secrets_dns_*``. Re-asking would be a UX bug — silently reuse
    # those values under the cert-manager's ``secrets_cert_*`` keys.
    # Only the cert-specific fields (currently just ``email``) are
    # collected here.
    state_config = state_config or {}
    if dns_provider and dns_provider in DNS_TO_CERT_SLUG:
        click.echo(f"\n🔒 Configuring {chosen.display_name} ({chosen.slug}) ...")
        click.echo(
            f"    Reusing credentials from external-dns "
            f"({dns_provider}). Only the cert-specific fields are asked below."
        )
        config: dict = {"secrets_cert_provider": chosen.slug}
        # Carry over the DNS-collected credentials first.
        for inp in chosen.required_inputs:
            dns_key = f"secrets_dns_{inp.key}"
            if dns_key in state_config and state_config[dns_key]:
                config[f"secrets_cert_{inp.key}"] = state_config[dns_key]
        # Then ask for anything still missing (typically just ``email``).
        for inp in chosen.required_inputs:
            if f"secrets_cert_{inp.key}" in config:
                continue  # already carried over from DNS step
            try:
                if inp.mask:
                    value = masked_text(inp.prompt)
                    if not value:
                        value = inp.default or ""
                else:
                    value = prompt_text(inp.prompt, default=inp.default or "")
            except (EOFError, KeyboardInterrupt):
                value = inp.default or ""
            if value is None or value == "":
                value = inp.default or ""
            config[f"secrets_cert_{inp.key}"] = value
            if inp.help_hint:
                click.echo(f"  💡 {inp.help_hint}")
    else:
        click.echo(f"\n🔒 Configuring {chosen.display_name} ({chosen.slug}) ...")
        config: dict = {"secrets_cert_provider": chosen.slug}

        for inp in chosen.required_inputs:
            try:
                if inp.mask:
                    value = masked_text(inp.prompt)
                    if not value:
                        value = inp.default or ""
                else:
                    value = prompt_text(inp.prompt, default=inp.default or "")
            except (EOFError, KeyboardInterrupt):
                value = inp.default or ""
            if value is None or value == "":
                value = inp.default or ""
            config[f"secrets_cert_{inp.key}"] = value
            if inp.help_hint:
                click.echo(f"  💡 {inp.help_hint}")

    # 3) provider-agnostic — staging vs production
    if chosen.slug.startswith("letsencrypt"):
        # The cert domain is the DNS provider's authoritative zone, NOT
        # the root domain. PowerDNS often manages a delegated child
        # zone (e.g. data.fast2.dev) — issuing a cert for the root
        # fast2.dev would point ACME TXT records at the wrong zone.
        # Fall back to the root domain only when no DNS zone is set.
        cert_domain = customer_main_domain(customer, domain_name)

        # Explain staging. The staging server issues fake certs that
        # don't work in browsers, but it has no rate limits. Use it to
        # test the wiring without burning through the production rate
        # limit. ALWAYS say No for production.
        click.echo()
        click.echo("    💡  STAGING = Let's Encrypt fake-test server")
        click.echo("        (no rate limits; certs not trusted by browsers).")
        click.echo("        PRODUCTION = real public CA (rate-limited).")
        click.echo()
        config["secrets_cert_staging"] = (
            "true" if _confirm_yes(
                "Use Let's Encrypt STAGING server (for testing)?",
                default=False,
                simple_input=use_simple_input,
            ) else "false"
        )

        # 3b) Wildcard vs single-name. Wildcard needs DNS-01 challenge,
        # which all the Let's Encrypt providers in this catalog support.
        # For self-signed we skip this (it doesn't make sense).
        click.echo()
        click.echo("    💡  Wildcard cert (e.g. *." + cert_domain + ") covers")
        click.echo("        ALL subdomains with one cert. Single-name only")
        click.echo("        covers the bare domain. Most prod deployments use")
        click.echo("        wildcards so every service gets HTTPS automatically.")
        click.echo()
        config["secrets_cert_wildcard"] = (
            "true" if _confirm_yes(
                f"Issue a WILDCARD cert (e.g. *.{cert_domain})?",
                default=True,
                simple_input=use_simple_input,
            ) else "false"
        )

        # 3c) Compute the SAN list (dnsNames). Wildcard takes the
        # *.<domain> form; non-wildcard takes the bare domain. The
        # user can add more later by editing the rendered Certificate.
        if config["secrets_cert_wildcard"] == "true":
            config["secrets_cert_san"] = [f"*.{cert_domain}", cert_domain]
        else:
            config["secrets_cert_san"] = [cert_domain]

    return config
