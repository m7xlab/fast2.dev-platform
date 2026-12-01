"""Postgres helpers for the Lightdash catalog."""
from __future__ import annotations

import os
from typing import Any, Callable

import psycopg2

from .util import InitError, info

ORG_ID = 1
TOKEN_DESCRIPTION = "lightdash_agent_ci_access_token"

# CREATE FUNCTION cannot take a bind param for the hash literal. The hash is
# interpolated only after assert_sha256_hex() has checked it is 64 hex chars.
TRIGGER_SQL = """
CREATE OR REPLACE FUNCTION update_first_user_role()
RETURNS TRIGGER AS $$
BEGIN
    IF (SELECT count(*) FROM public.organization_memberships WHERE organization_id = NEW.organization_id) = 1 THEN
        UPDATE public.organization_memberships
        SET role = 'admin'
        WHERE user_id = NEW.user_id AND organization_id = NEW.organization_id;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM public.personal_access_tokens WHERE description = 'lightdash_agent_ci_access_token') THEN
        INSERT INTO public.personal_access_tokens(
            created_by_user_id, description, token_hash, expires_at)
        VALUES (NEW.user_id, 'lightdash_agent_ci_access_token', '{hash}', NULL);
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS set_first_admin ON public.organization_memberships;
CREATE TRIGGER set_first_admin
AFTER INSERT ON public.organization_memberships
FOR EACH ROW
EXECUTE FUNCTION update_first_user_role();
"""


def connect_kwargs() -> dict[str, Any]:
    return {
        "dbname": os.environ.get("BI_DB", "bi"),
        "user": os.environ.get("BI_DB_USER", "bi"),
        "password": os.environ.get("BI_DB_PASSWORD", ""),
        "port": os.environ.get("BI_DB_PORT", "5432"),
        "host": os.environ.get("BI_DB_HOST", "localhost"),
    }


def connect(factory: Callable[..., Any] | None = None):
    opener = factory or psycopg2.connect
    return opener(**connect_kwargs())


def schema_ready(conn) -> bool | None:
    """True = ready and no org yet; False = org exists; None = schema not ready."""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM public.organizations WHERE organization_id = %s;", (ORG_ID,))
            if cur.fetchone():
                return False
            return True
    except psycopg2.errors.UndefinedTable:
        return None
    except psycopg2.Error as exc:
        info(f"database not ready: {exc}")
        return None


def create_organization(conn, domain: str, token_hash: str) -> None:
    name = domain.split(".")[0].capitalize() if domain else "Fast2dev"
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO public.organizations (organization_name) VALUES (%s) RETURNING organization_uuid;",
                (name,),
            )
            row = cur.fetchone()
            if not row:
                raise InitError("INSERT organizations returned no uuid")
            org_uuid = row[0]
            cur.execute(
                """
                INSERT INTO public.organization_allowed_email_domains(organization_uuid, email_domains, role)
                VALUES (%s, %s, %s);
                """,
                (org_uuid, f"{{{domain}}}", "member"),
            )
            cur.execute(TRIGGER_SQL.format(hash=token_hash))
        conn.commit()
        info(f"created organization {name!r} and CI token trigger")
    except Exception:
        conn.rollback()
        raise
