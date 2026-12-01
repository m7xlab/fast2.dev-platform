# Roadmap

This roadmap shows direction, not commitments. Priorities change with feedback from users,
so tell us what matters to you in [Discussions](https://github.com/m7xlab/fast2.dev-platform/discussions).

## Shipped in v1.0

- Six-phase installer with interactive and unattended modes, `--upgrade`, `--destroy` and restore from the deployment repository
- Google Cloud (GKE) and any Kubernetes cluster via kubeconfig
- Console with dbt project management, data quality (f2dq), data catalog (f2dc), platform metrics and alerts
- MCP hub: one Keycloak-protected endpoint for AI agents across the platform
- Replication with Apache SeaTunnel and Airbyte, batch and CDC
- dbt Core, Apache Airflow 3, Argo Workflows
- Superset and Lightdash, DataHub, code-server and JupyterLab
- Keycloak single sign-on, Vault and External Secrets, automatic TLS, Prometheus and Grafana

## Next

- AWS (EKS) to general availability
- Published Helm chart repository and signed release images
- Guided upgrades between minor versions
- More data quality checks and alert routing in f2dq

## Later

- Azure (AKS) and Oracle Cloud support
- Lakehouse storage option
- Additional warehouse targets and replication connectors

## Status by target

| Target | Status |
|---|---|
| Google Cloud (GKE) | Generally available |
| Any Kubernetes (kubeconfig) | Generally available |
| AWS (EKS) | Preview |
| Azure (AKS) | Planned |
| Oracle Cloud | Planned |
