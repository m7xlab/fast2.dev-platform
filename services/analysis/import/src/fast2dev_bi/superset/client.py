"""Superset REST client used to upsert the warehouse connection and datasets."""
from __future__ import annotations

import os
from typing import Any

import requests

from ..util import BIError, info
from ..warehouse import platform
from .warehouse import connection_payload


class SupersetClient:
    def __init__(self, url: str, username: str, password: str, *, location: str | None = None) -> None:
        self.url = url.rstrip("/")
        self.username = username
        self.password = password
        self.session = requests.Session()
        self.warehouse = platform()
        self.location = (location or "").strip() or None
        self.database_preexisted = False

    def login(self) -> None:
        login = self.session.post(
            f"{self.url}/api/v1/security/login",
            json={"password": self.password, "provider": "db", "refresh": True, "username": self.username},
        )
        self._raise(login, "Superset login")
        token = login.json().get("access_token")
        if not token:
            raise BIError("Superset login did not return an access token")
        csrf_url = f"{self.url}/api/v1/security/csrf_token/"
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Referer": csrf_url,
        })
        csrf = self.session.get(csrf_url)
        self._raise(csrf, "Superset CSRF token")
        self.session.headers["X-CSRFToken"] = csrf.json()["result"]
        info("authenticated with Superset")

    def _raise(self, response: requests.Response, operation: str) -> None:
        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            detail = response.text
            try:
                detail = str(response.json())
            except ValueError:
                pass
            raise BIError(f"{operation} failed ({response.status_code}): {detail}") from exc

    def _norm(self, name: str | None) -> str:
        if not name:
            return ""
        return name.upper() if self.warehouse == "snowflake" else name

    def databases(self) -> list[dict[str, Any]]:
        response = self.session.get(f"{self.url}/api/v1/database/")
        self._raise(response, "list databases")
        out = []
        for db in response.json().get("result") or []:
            out.append({"name": self._norm(db.get("database_name")), "id": db.get("id"), "backend": db.get("backend")})
        return out

    def ensure_database(self, database_name: str) -> str:
        wanted = self._norm(database_name)
        for db in self.databases():
            if db["name"] == wanted:
                info(f"Superset database {wanted} already exists (id={db['id']})")
                self.database_preexisted = True
                return str(db["id"])
        payload = {"database_name": wanted, **connection_payload(wanted, location=self.location)}
        response = self.session.post(f"{self.url}/api/v1/database/", json=payload)
        self._raise(response, "create database")
        db_id = response.json().get("id")
        if not db_id:
            raise BIError("Superset create database returned no id")
        info(f"created Superset database {wanted} (id={db_id})")
        return str(db_id)

    def datasets(self, db_id: str, schema: str) -> dict[str, dict[str, Any]]:
        schema_filter = schema.upper() if self.warehouse == "snowflake" else schema
        found: dict[str, dict[str, Any]] = {}
        page = 0
        while True:
            if self.warehouse == "bigquery":
                q = (
                    f"(page_size:100,page:{page},order_column:changed_on_delta_humanized,"
                    f"order_direction:asc,filters:!((col:table_name,opr:nct,value:archived),"
                    f"(col:sql,opr:dataset_is_null_or_empty,value:true)))"
                )
            else:
                q = (
                    f"(page_size:100,page:{page},order_column:changed_on_delta_humanized,"
                    f"order_direction:asc,filters:!((col:table_name,opr:nct,value:archived),"
                    f"(col:sql,opr:dataset_is_null_or_empty,value:true),"
                    f"(col:schema,opr:eq,value:{schema_filter})))"
                )
            response = self.session.get(f"{self.url}/api/v1/dataset/?q={q}")
            self._raise(response, "list datasets")
            rows = response.json().get("result") or []
            if not rows:
                break
            for row in rows:
                if str(row.get("database", {}).get("id")) != str(db_id):
                    continue
                if (row.get("schema") or "") != schema_filter and self.warehouse == "bigquery":
                    continue
                owners = row.get("owners") or []
                if owners and owners[0].get("id") != 1:
                    continue
                key = f"{row['schema']}.{row['table_name']}"
                found[key] = {
                    "name": row["table_name"],
                    "schema": row["schema"],
                    "dataset_id": row["id"],
                }
            page += 1
        return found

    def ensure_dataset(self, db_id: str, schema: str, table_name: str) -> str | None:
        if self.warehouse == "snowflake":
            schema = schema.upper()
            table_name = table_name.upper()
        existing = self.datasets(db_id, schema)
        key = f"{schema}.{table_name}"
        if key in existing:
            info(f"dataset {key} already exists (id={existing[key]['dataset_id']})")
            return str(existing[key]["dataset_id"])
        response = self.session.post(
            f"{self.url}/api/v1/dataset/",
            json={"table_name": table_name, "schema": schema, "database": db_id},
        )
        if response.status_code == 422:
            # Table missing in warehouse (e.g. seed/snapshot not built by empty run).
            from ..util import warn
            warn(f"skip dataset {schema}.{table_name}: not found in warehouse ({response.status_code})")
            return None
        self._raise(response, f"create dataset {schema}.{table_name}")
        dataset_id = response.json().get("id")
        info(f"created dataset {schema}.{table_name} (id={dataset_id})")
        return str(dataset_id) if dataset_id else None

    def update_dataset(self, dataset_id: str, body: dict[str, Any]) -> None:
        response = self.session.put(f"{self.url}/api/v1/dataset/{dataset_id}", json=body)
        self._raise(response, f"update dataset {dataset_id}")

    def delete_dataset(self, dataset_id: str) -> None:
        response = self.session.delete(f"{self.url}/api/v1/dataset/{dataset_id}")
        self._raise(response, f"delete dataset {dataset_id}")

    def delete_database(self, database_id: str) -> None:
        response = self.session.delete(f"{self.url}/api/v1/database/{database_id}")
        self._raise(response, f"delete database {database_id}")

    def ensure_role(self, db_name: str, db_id: str) -> None:
        role_name = f"{db_name}-dbt-role"
        roles = self.session.get(f"{self.url}/api/v1/security/roles/")
        self._raise(roles, "list roles")
        role_id = None
        for role in roles.json().get("result") or []:
            if role.get("name") == role_name:
                role_id = role["id"]
                break
        if role_id is None:
            created = self.session.post(f"{self.url}/api/v1/security/roles/", json={"name": role_name})
            self._raise(created, "create role")
            role_id = created.json().get("id")
            info(f"created role {role_name}")
        permission_name = f"[{db_name}].(id:{db_id})"
        permission_id = self._permission_id(permission_name)
        if not permission_id:
            return
        current = self.session.get(f"{self.url}/api/v1/security/roles/{role_id}/permissions/")
        self._raise(current, "list role permissions")
        existing = current.json().get("result") or []
        if any((p.get("id") == permission_id) for p in existing if isinstance(p, dict)):
            return
        added = self.session.post(
            f"{self.url}/api/v1/security/roles/{role_id}/permissions",
            json={"permission_view_menu_ids": [permission_id]},
        )
        self._raise(added, "grant database_access")

    def _permission_id(self, view_menu_name: str) -> str | None:
        page = 0
        while True:
            response = self.session.get(
                f"{self.url}/api/v1/security/permissions-resources/?q=(page_size:100,page:{page})"
            )
            self._raise(response, "list permissions")
            rows = response.json().get("result") or []
            if not rows:
                return None
            for row in rows:
                view = row.get("view_menu") or {}
                perm = row.get("permission") or {}
                if view.get("name") == view_menu_name and perm.get("name") == "database_access":
                    return row.get("id")
            page += 1

    def cleanup_test(self, db_id: str, schema: str) -> None:
        target = os.getenv("TARGET", "")
        if target not in {"test", "e2e", "e2e_test"}:
            return
        info("cleaning Superset datasets created for the test target")
        if self.warehouse == "snowflake":
            schema = schema.upper()
        for key, dataset in self.datasets(db_id, schema).items():
            info(f"deleting dataset {key}")
            self.delete_dataset(str(dataset["dataset_id"]))
        if not self.database_preexisted:
            self.delete_database(db_id)
        else:
            info("leaving the pre-existing database connection in place")
