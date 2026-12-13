"""Metabase REST client for database connections."""
from __future__ import annotations

from typing import Any

import requests

from ..util import BIError, info
from .warehouse import details


class MetabaseClient:
    def __init__(self, url: str, api_key: str) -> None:
        self.url = url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({"Content-Type": "application/json", "x-api-key": api_key})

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

    def databases(self) -> list[dict[str, Any]]:
        response = self.session.get(f"{self.url}/api/database")
        self._raise(response, "list Metabase databases")
        payload = response.json()
        if isinstance(payload, dict):
            return list(payload.get("data") or [])
        return list(payload or [])

    def find_id(self, name: str) -> int | None:
        wanted = name.upper()
        for db in self.databases():
            if str(db.get("name") or "").upper() == wanted:
                return int(db["id"])
        return None

    def upsert(self, name: str, datasets: list[str]) -> int:
        cfg = details(datasets)
        body = {
            "name": name,
            "engine": cfg["engine"],
            "details": cfg["details"],
            "is_full_sync": True,
            "is_on_demand": False,
        }
        existing = self.find_id(name)
        if existing:
            response = self.session.put(f"{self.url}/api/database/{existing}", json=body)
            self._raise(response, f"update Metabase database {name}")
            info(f"updated Metabase database {name} (id={existing})")
            return existing
        response = self.session.post(f"{self.url}/api/database", json=body)
        self._raise(response, f"create Metabase database {name}")
        db_id = response.json().get("id")
        info(f"created Metabase database {name} (id={db_id})")
        return int(db_id)

    def hide_other_schemas(self, db_id: int, keep: list[str]) -> list[int]:
        """Hide synced tables outside the project's schemas, for drivers without a schema filter."""
        response = self.session.get(f"{self.url}/api/database/{db_id}/metadata", params={"include_hidden": "true"})
        self._raise(response, f"read Metabase database {db_id} metadata")
        wanted = {s.lower() for s in keep}
        ids = [
            int(t["id"]) for t in response.json().get("tables") or []
            if str(t.get("schema") or "").lower() not in wanted and t.get("visibility_type") != "hidden"
        ]
        if ids:
            response = self.session.put(f"{self.url}/api/table", json={"ids": ids, "visibility_type": "hidden"})
            self._raise(response, f"hide tables outside {sorted(wanted)}")
        info(f"hid {len(ids)} Metabase table(s) outside schemas {sorted(wanted)}")
        return ids

    def delete(self, name: str) -> None:
        db_id = self.find_id(name)
        if not db_id:
            info(f"Metabase database {name} not found; nothing to delete")
            return
        response = self.session.delete(f"{self.url}/api/database/{db_id}")
        self._raise(response, f"delete Metabase database {name}")
        info(f"deleted Metabase database {name} (id={db_id})")
