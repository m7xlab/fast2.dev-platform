# fast2dev-lightdash-init

Kubernetes Job that waits for the Lightdash Postgres schema, then creates the
first organization, allowed email domain, and a trigger that:

- promotes the first member to admin
- inserts the CI personal access token (`lightdash_agent_ci_access_token`)

Idempotent: exits 0 if `organizations.organization_id = 1` already exists.

```
fast2dev-lightdash-init
```

## Environment

Same variables the Helm Job already injects:

- `BI_DB`, `BI_DB_HOST`, `BI_DB_PORT`, `BI_DB_USER`, `BI_DB_PASSWORD`
- `BI_CUSTOMER_ROOT_DOMAIN`
- `BI_CUSTOMER_ROOT_USER_API_TOKEN` (required; hashed with SHA-256)

## Development

```bash
pip install -e '.[test]'
pytest
```
