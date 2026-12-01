# fast2dev Control Plane

The unified FastAPI + React/Vite SPA that replaces the legacy User Console (`services/console/data-platform-ui-core`), the dbt-init API (`services/console/data-platform-init-core`), and the DCDQ meta-collector (`services/console/meta-api`).

## Stack

- **Backend** — FastAPI 0.115 on Python 3.12, SQLAlchemy 2.x async, Alembic, Authlib OIDC, APScheduler, kubernetes-asyncio.
- **Frontend** — React 18 + Vite + TypeScript + shadcn/ui + TanStack Query + React Router + Zustand.
- **Catalog** — fork of [datnguye/dbt-docs](https://github.com/datnguye/dbt-docs); parses `manifest.json` + `catalog.json` via sqlglot + dbterd.
- **Quality** — f2dq (fast2.dev Data Quality, dbt package `f2dq`); runs in-pod via APScheduler.

## Dev quickstart

```bash
# Backend
uv venv && source .venv/bin/activate
uv pip install -e .
cp .env.example .env  # fill in DB + Keycloak
RUN_MIGRATIONS_ON_STARTUP=true uvicorn app.main:app --reload

# Frontend
cd frontend && npm install && npm run dev
```

## Helm install

```bash
helm upgrade --install control-plane charts/data_services_charts/control_plane/ \
  -n control-plane --create-namespace \
  -f <rendered-values.yaml>
```

## Environment matrix

See `.env.example` and the plan's §2.4 — every var is required and validated at startup.

## Routes

See the plan's §2.3 for the full Flask → React route map.
