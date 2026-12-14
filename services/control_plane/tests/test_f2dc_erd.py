"""f2dc entity-relationship diagram: dbterd algorithms merged, switch on/off.

``fixtures/f2dc_erd_shop`` is a real ``dbt parse`` manifest (macros and docs
stripped) of a four-model project that declares one relationship per
algorithm:

* ``fct_orders.customer_id -> dim_customers`` — a ``relationships`` test;
* ``fct_orders.product_id -> dim_products`` — a contract ``foreign_key``;
* ``fct_orders.store_id -> dim_stores`` — semantic model entities.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.deps import Principal
from app.f2dc_engine.artifacts import load_artifacts
from app.f2dc_engine.erd import ERD_ALGOS, build_erd
from app.f2dc_engine.generate import build_data

FIXTURE = Path(__file__).parent / "fixtures" / "f2dc_erd_shop"
PKG = "model.erd_shop"


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    project = tmp_path / "erd_shop"
    shutil.copytree(FIXTURE, project)
    return project


def _pairs(erd: dict) -> dict[tuple[str, str], dict]:
    return {(e["from_id"], e["to_id"]): e for e in erd["edges"]}


def test_all_three_algorithms_are_merged(shop: Path) -> None:
    manifest, catalog = load_artifacts(shop / "target")
    erd = build_erd(manifest, catalog, shop / "target")

    pairs = _pairs(erd)
    assert set(pairs) == {
        (f"{PKG}.fct_orders", f"{PKG}.dim_customers"),
        (f"{PKG}.fct_orders", f"{PKG}.dim_products"),
        (f"{PKG}.fct_orders", f"{PKG}.dim_stores"),
    }
    assert pairs[(f"{PKG}.fct_orders", f"{PKG}.dim_customers")]["algos"] == ["test_relationship"]
    assert pairs[(f"{PKG}.fct_orders", f"{PKG}.dim_products")]["algos"] == ["model_contract"]
    assert pairs[(f"{PKG}.fct_orders", f"{PKG}.dim_stores")]["algos"] == ["semantic"]
    assert pairs[(f"{PKG}.fct_orders", f"{PKG}.dim_stores")]["label"] == "semantic model"
    assert erd["algos"] == list(ERD_ALGOS)
    assert erd["algo"] == "test_relationship+model_contract+semantic"
    assert erd["failed_algos"] == []


def test_key_flags(shop: Path) -> None:
    manifest, catalog = load_artifacts(shop / "target")
    erd = build_erd(manifest, catalog, shop / "target")
    cols = {
        (n["id"], c["name"]): c for n in erd["nodes"] for c in n["columns"]
    }
    # unique + not_null tests
    assert cols[(f"{PKG}.dim_customers", "customer_id")]["is_primary_key"]
    # contract primary_key constraint (carried over from dbterd)
    assert cols[(f"{PKG}.dim_products", "product_id")]["is_primary_key"]
    # every FK column on the child side
    for col in ("customer_id", "product_id", "store_id"):
        assert cols[(f"{PKG}.fct_orders", col)]["is_foreign_key"], col
    assert not cols[(f"{PKG}.fct_orders", "amount")]["is_foreign_key"]


def _payload(edges: list[dict]) -> dict:
    return {"nodes": [], "edges": edges}


def test_same_edge_from_two_algorithms_is_kept_once(shop: Path) -> None:
    manifest, catalog = load_artifacts(shop / "target")
    edge = {
        "from_id": f"{PKG}.fct_orders",
        "to_id": f"{PKG}.dim_customers",
        "from_columns": ["Customer_ID"],
        "to_columns": ["customer_id"],
    }

    def runner(_dir: Path, algo: str) -> dict:
        return _payload([edge] if algo in ("test_relationship", "semantic") else [])

    erd = build_erd(manifest, catalog, shop / "target", runner=runner)
    assert len(erd["edges"]) == 1
    assert erd["edges"][0]["algos"] == ["test_relationship", "semantic"]
    assert erd["edges"][0]["label"] == "relationships test, semantic model"


def test_failing_algorithm_is_skipped(shop: Path) -> None:
    manifest, catalog = load_artifacts(shop / "target")

    def runner(_dir: Path, algo: str) -> dict:
        if algo == "model_contract":
            raise ValueError("unsupported manifest")
        if algo == "semantic":
            raise SystemExit(2)
        return _payload([{"from_id": f"{PKG}.fct_orders", "to_id": f"{PKG}.dim_customers"}])

    erd = build_erd(manifest, catalog, shop / "target", runner=runner)
    assert len(erd["edges"]) == 1
    assert erd["failed_algos"] == ["model_contract", "semantic"]
    assert erd["algo"] == "test_relationship"


def test_edges_to_unknown_nodes_are_dropped(shop: Path) -> None:
    manifest, catalog = load_artifacts(shop / "target")

    def runner(_dir: Path, _algo: str) -> dict:
        return _payload([{"from_id": f"{PKG}.fct_orders", "to_id": "model.other_pkg.x"}])

    erd = build_erd(manifest, catalog, shop / "target", runner=runner)
    assert erd["edges"] == []
    assert erd["algo"] == "none"


def test_switch_off_skips_the_erd(shop: Path) -> None:
    data = build_data(shop, erd_enabled=False)
    assert data["erd"] == {"nodes": [], "edges": []}
    assert data["metadata"]["erd_enabled"] is False
    assert data["metadata"]["erd_algo"] == "off"


def test_switch_on_is_the_default(shop: Path) -> None:
    data = build_data(shop)
    assert data["metadata"]["erd_enabled"] is True
    assert len(data["erd"]["edges"]) == 3
    assert data["metadata"]["engine_version"] == "1.1.0"


# ---------------------------------------------------------------------------
# PATCH /api/f2dc/projects/{name}/settings
# ---------------------------------------------------------------------------

ADMIN = Principal(
    sub="admin", username="admin",
    group_paths=["Data Platform Services/Data_Catalog"], realm_roles=["admin"],
)
USER = Principal(
    sub="user", username="user",
    group_paths=["Data Platform Services/Data_Catalog"],
)


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch):
    import app.routers.f2dc as f2dc_router
    from app.security.keycloak import get_current_principal

    state: dict[str, Any] = {"demo": True, "regens": []}

    async def fake_set(name: str, value: bool):
        if name not in state:
            return None
        changed = state[name] is not value
        state[name] = value
        return changed

    class _Runner:
        def regenerate(self, name: str, *, trigger: str = "manual"):
            state["regens"].append((name, trigger))

    monkeypatch.setattr(f2dc_router, "_set_erd_enabled", fake_set)
    monkeypatch.setattr(f2dc_router, "get_runner", lambda: _Runner())

    def make(principal: Principal) -> TestClient:
        app = FastAPI()
        app.include_router(f2dc_router.router)
        app.dependency_overrides[get_current_principal] = lambda: principal
        return TestClient(app)

    return make, state


def test_admin_turns_erd_off_and_a_rebuild_starts(api) -> None:
    make, state = api
    r = make(ADMIN).patch("/api/f2dc/projects/demo/settings", json={"erd_enabled": False})
    assert r.status_code == 200
    assert r.json() == {"name": "demo", "erd_enabled": False, "rebuilding": True}
    assert state["demo"] is False
    assert state["regens"] == [("demo", "settings")]


def test_unchanged_setting_does_not_rebuild(api) -> None:
    make, state = api
    r = make(ADMIN).patch("/api/f2dc/projects/demo/settings", json={"erd_enabled": True})
    assert r.status_code == 200
    assert r.json()["rebuilding"] is False
    assert state["regens"] == []


def test_non_admin_is_forbidden(api) -> None:
    make, _ = api
    r = make(USER).patch("/api/f2dc/projects/demo/settings", json={"erd_enabled": False})
    assert r.status_code == 403


@pytest.mark.parametrize(
    "body", [{"erd_enabled": "no"}, {"erd_enabled": True, "x": 1}, {}],
)
def test_invalid_body_is_422(api, body) -> None:
    make, _ = api
    r = make(ADMIN).patch("/api/f2dc/projects/demo/settings", json=body)
    assert r.status_code == 422


def test_unknown_project_is_404(api) -> None:
    make, _ = api
    r = make(ADMIN).patch("/api/f2dc/projects/nope/settings", json={"erd_enabled": False})
    assert r.status_code == 404
