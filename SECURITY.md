# Security Policy

## Supported versions

| Version | Supported |
|---|---|
| 1.x | Yes |
| < 1.0 | No |

Security fixes are released as patch versions of the latest minor release.

## Reporting a vulnerability

Please do not report security vulnerabilities through public issues, discussions or pull requests.

Report them privately through
[GitHub Security Advisories](https://github.com/m7xlab/fast2.dev-platform/security/advisories/new),
or by email to **security@fast2.dev**.

Include as much of the following as you can:

- The affected component (installer, console, a specific service or chart) and version
- Steps to reproduce, or a proof of concept
- The impact you expect an attacker could achieve
- Any suggested mitigation

## What to expect

| Step | Target |
|---|---|
| Acknowledgement | Within 3 business days |
| Initial assessment | Within 7 business days |
| Fix or mitigation for critical issues | Within 30 days |

We will keep you informed throughout, coordinate a disclosure date with you, and credit you in
the release notes unless you prefer to remain anonymous.

## Scope

In scope: the code in this repository and the `m7xlab/fast2dev-*` images on Docker Hub.

Vulnerabilities in upstream projects (for example Airflow, Superset or Keycloak) should be
reported to those projects. Let us know as well if fast2.dev's configuration makes them
exploitable, so we can ship a mitigation.

## Security design

- Single sign-on through Keycloak for every tool
- Credentials stored in HashiCorp Vault and delivered through External Secrets, never in Git
- TLS on every endpoint, with certificates issued and renewed automatically
- The platform runs entirely in your own cloud account or data centre
