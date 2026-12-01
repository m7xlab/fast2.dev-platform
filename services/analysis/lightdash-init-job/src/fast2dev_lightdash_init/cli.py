"""``fast2dev-lightdash-init``: wait for Lightdash Postgres, then seed org + CI token."""
from __future__ import annotations

import hashlib
import os
import sys
import time
from functools import wraps

import click

from . import __version__, db
from .util import InitError, assert_sha256_hex, error, info, require_env


def handled(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except InitError as exc:
            error(str(exc))
            sys.exit(1)

    return wrapper


def token_hash(token: str) -> str:
    return assert_sha256_hex(hashlib.sha256(token.encode()).hexdigest())


@click.command()
@click.version_option(__version__)
@click.option("--interval", default=10, show_default=True, help="Seconds between readiness polls.")
@click.option("--attempts", default=0, show_default=True, help="0 means wait forever.")
@handled
def main(interval: int, attempts: int) -> None:
    """Create the first Lightdash organization if it does not already exist."""
    creds = require_env("BI_CUSTOMER_ROOT_USER_API_TOKEN")
    domain = os.environ.get("BI_CUSTOMER_ROOT_DOMAIN", "demo.fast2.dev")
    digest = token_hash(creds["BI_CUSTOMER_ROOT_USER_API_TOKEN"])

    n = 0
    while True:
        n += 1
        conn = None
        try:
            conn = db.connect()
            ready = db.schema_ready(conn)
            if ready is False:
                info("organization already exists; nothing to do")
                return
            if ready is True:
                db.create_organization(conn, domain, digest)
                return
            info("waiting for the Lightdash schema")
        except InitError:
            raise
        except Exception as exc:
            info(f"waiting for database: {exc}")
        finally:
            if conn is not None:
                conn.close()
        if attempts and n >= attempts:
            raise InitError(f"database was not ready after {attempts} attempts")
        time.sleep(interval)
