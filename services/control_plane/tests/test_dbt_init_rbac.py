"""Project initialization: only Administrators and Users may create projects."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.deps import Principal
from app.routers import dbt_init
from app.security.keycloak import get_current_principal

INIT_GROUP = "Data Platform Services/Data_Project_Initialization"
VIEWER = Principal(sub="v", username="viewer", group_paths=[INIT_GROUP], realm_roles=["Viewer"])


@pytest.mark.parametrize("kind", ["k8s", "gke", "api", "bash"])
def test_viewer_cannot_initialize_projects(kind):
    app = FastAPI()
    app.include_router(dbt_init.router)
    app.dependency_overrides[get_current_principal] = lambda: VIEWER
    prefix = dbt_init.router.prefix
    resp = TestClient(app).post(f"{prefix}/{kind}", json={})
    assert resp.status_code == 403
