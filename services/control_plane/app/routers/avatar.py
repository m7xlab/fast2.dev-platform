"""Profile avatar upload router.

Lets the authenticated user upload a profile picture. The image is
validated (PNG / JPEG / WebP, <=5 MiB), re-encoded to a 256x256
center-cropped PNG via Pillow, and persisted on the ``User`` row as
``avatar_data`` (Postgres LargeBinary) plus a matching ``avatar_mime``.
The ``User.avatar_url`` column is updated to point at the same-origin
GET endpoint ``/api/profile/avatar/{id}`` which serves the bytes
straight from Postgres, so the topbar avatar and profile page both
update after a successful upload.

Routes
------
  * ``POST   /api/profile/avatar``            multipart upload
  * ``GET    /api/profile/avatar/{user_id}``  serve the bytes
  * ``DELETE /api/profile/avatar/{user_id}``  clear the bytes + reset
  * ``POST   /api/profile/avatar/url``        fetch + store from URL

Storage
-------
Avatars live on the ``User`` row (``avatar_data`` / ``avatar_mime``)
instead of on disk or on RustFS. We deliberately reuse the same endpoint
shape so the SPA's <img src="/api/profile/avatar/{id}"> keeps working
unchanged.

History: an earlier implementation wrote the re-encoded
PNG to RustFS via the same ``minio`` client that ``app/services/dbt_cli.py``
uses for dbt artifacts. That required a write credential on the
``dbt-project-archive`` bucket and an ingress-routable S3 endpoint from
every cluster. Avatars are tiny (<=5 MiB, re-encoded to ~20-80 KiB) and
per-user, so they're a much better fit for a database column. dbt
artifacts still go through RustFS — that path is untouched.

Authorisation
-------------
  * POST / DELETE   require an authenticated user (any role). A user
    can only delete their own avatar (matches the read access below).
  * GET             same-origin cookie auth is sufficient — any logged-in
    user can read any other user's avatar.
"""
from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import socket
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.deps import current_user
from app.models.user import User
from app.security.dependencies import persist_dev_user_preferences
from app.security.keycloak import Principal, get_current_principal

logger = logging.getLogger("control_plane.avatar")

router = APIRouter(prefix="/api/profile/avatar", tags=["profile-avatar"])

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Avatar size + format constraints.
MAX_BYTES = 5 * 1024 * 1024  # 5 MiB
ALLOWED_MIME = {"image/png", "image/jpeg", "image/jpg", "image/webp"}
RESIZE_DIM = 256  # px
# Every avatar is normalised to PNG so we don't have to
# remember the source encoding. ``avatar_mime`` is still written for
# forward-compat (future WebP support without another migration).
DEFAULT_AVATAR_MIME = "image/png"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _avatar_public_url(user_id: int, png_bytes: bytes | None = None) -> str:
    """The avatar URL the SPA stores on ``User.avatar_url``.

    We use the same relative path scheme so the SPA can render the
    image from any host (HTTPS ingress, localhost dev, ...). The GET
    handler at this path serves the bytes from ``User.avatar_data``.

    When ``png_bytes`` is provided, a short content hash is appended as
    ``?v=``. The GET handler ignores the query string, but the browser
    treats it as a new URL, so a replacement photo is not stuck behind
    the ``Cache-Control`` max-age of the previous image.
    """
    url = f"/api/profile/avatar/{user_id}"
    if png_bytes:
        digest = hashlib.sha256(png_bytes).hexdigest()[:12]
        return f"{url}?v={digest}"
    return url


def _load_dev_user_avatar_path():
    """Return the dev-bypass user's avatar file path if set.

    The synthetic dev user has ``id == -1`` and is never persisted to
    the DB, so the avatar has to live somewhere on disk for the
    dev-bypass flow. We use the same ``/tmp/control-plane/avatars``
    legacy root as the earlier disk fallback so the path stays
    predictable for the SPA (no collision with real PKs).
    """
    override = os.getenv("AVATAR_STORAGE_PATH")
    if override:
        root = Path(override)
    else:
        legacy = Path("/data/avatars")
        root = legacy if (legacy.is_dir() or legacy.parent.is_dir()) else Path(
            "/tmp/control-plane/avatars"
        )
    root.mkdir(parents=True, exist_ok=True)
    return root / "dev-bypass.png"


def _dev_user_payload() -> dict[str, Any] | None:
    """Read the dev-bypass user's prefs (or None if dev bypass inactive)."""
    from app.security.dependencies import _load_dev_preferences

    return _load_dev_preferences()


async def _resolve_user(
    user: User,
    principal: Principal,
    db: AsyncSession,
) -> User | None:
    """Return the DB row for the avatar owner, or None for dev-bypass.

    Falls back to creating a row from the JWT principal if the
    ``current_user`` dependency returned a synthetic in-memory user
    with no DB backing (defensive — shouldn't happen in practice).
    """
    if user.id == -1 and (user.keycloak_sub or "").startswith("dev-"):
        return None
    if user.id and user.id > 0:
        return user
    # Defensive — current_user normally inserts a row on first login,
    # but if a user hit /api/profile/avatar before /api/auth/me
    # flushed the row we want to be tolerant.
    res = await db.execute(select(User).where(User.keycloak_sub == principal.sub))
    row = res.scalar_one_or_none()
    if row is None:
        from datetime import datetime, timezone

        row = User(
            keycloak_sub=principal.sub,
            email=principal.email or "",
            preferred_username=principal.username,
            first_name=(principal.name or "").split(" ", 1)[0] or None,
            last_name=(
                (principal.name or "").split(" ", 1)[1]
                if (principal.name and " " in principal.name)
                else None
            ),
            avatar_url=principal.avatar_url,
            preferences={},
            last_login_at=datetime.now(timezone.utc),
        )
        db.add(row)
        await db.flush()
    return row


def _validate_and_reencode(raw: bytes) -> bytes:
    """Decode ``raw`` as PNG/JPEG/WebP and return 256x256 PNG bytes.

    Raises ``HTTPException(400)`` with a friendly message on:
      * unsupported image format
      * broken / non-image bytes
      * Pillow refusing to process (e.g. huge pixel count)

    The re-encode is a forced full re-render through Pillow — we never
    trust the original encoding header to mean the bytes are actually a
    valid image, so we decode, then re-encode.
    """
    if len(raw) > MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"image too large (>{MAX_BYTES // (1024 * 1024)} MiB)",
        )
    try:
        with Image.open(BytesIO(raw)) as img:
            img.load()
            # Convert mode to RGB(A) for predictable PNG output.
            # RGBA / P / CMYK / L all normalise to RGBA here so the
            # 256x256 PNG always has a known alpha channel.
            if img.mode not in {"RGB", "RGBA"}:
                img = img.convert("RGBA")
            # Center-crop to a square at RESIZE_DIM px. We pick the
            # shorter side, center-crop, then resize — gives a clean
            # head-and-shoulders avatar regardless of input aspect.
            w, h = img.size
            side = min(w, h)
            left = (w - side) // 2
            top = (h - side) // 2
            img = img.crop((left, top, left + side, top + side))
            img = img.resize((RESIZE_DIM, RESIZE_DIM), Image.LANCZOS)
            buf = BytesIO()
            img.save(buf, format="PNG", optimize=True)
            return buf.getvalue()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        logger.info("avatar upload rejected: %s", exc)
        raise HTTPException(
            status_code=400,
            detail="not a valid PNG / JPEG / WebP image",
        ) from exc
    except Image.DecompressionBombError as exc:
        logger.warning("avatar decompression bomb: %s", exc)
        raise HTTPException(
            status_code=400,
            detail="image too large to process safely",
        ) from exc


def _persist_avatar_bytes(
    target: User,
    png_bytes: bytes,
    mime: str = DEFAULT_AVATAR_MIME,
) -> None:
    """Write the re-encoded bytes + mime onto a real ``User`` row.

    Updates ``avatar_url`` to the same-origin proxy URL so the SPA's
    <img src=...> keeps pointing at the GET handler. Existing
    ``avatar_url`` is overwritten — there's no value in keeping the
    Keycloak gravatar URL after the user picked a custom photo.
    """
    target.avatar_data = png_bytes
    target.avatar_mime = mime
    target.avatar_url = _avatar_public_url(target.id, png_bytes)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.post("", status_code=200)
async def upload_avatar(
    file: UploadFile = File(..., description="PNG / JPEG / WebP, max 5 MiB"),
    principal: Principal = Depends(get_current_principal),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Accept a multipart upload and persist it as the user's avatar."""
    # MIME check first — the browser-supplied content_type is a hint
    # but we ALSO verify the bytes decode as an image below.
    ctype = (file.content_type or "").lower()
    if ctype not in ALLOWED_MIME:
        raise HTTPException(
            status_code=415,
            detail=f"unsupported content-type {ctype!r}; expected one of {sorted(ALLOWED_MIME)}",
        )

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="empty file")
    if len(raw) > MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"image too large (>{MAX_BYTES // (1024 * 1024)} MiB)",
        )

    png_bytes = _validate_and_reencode(raw)

    target = await _resolve_user(user, principal, db)
    if target is None:
        # Dev-bypass user. Write to disk and update the on-disk prefs
        # so the next page reload still shows the custom avatar.
        path = _load_dev_user_avatar_path()
        path.write_bytes(png_bytes)
        existing = _dev_user_payload() or {}
        existing["avatar_url"] = _avatar_public_url(-1, png_bytes)
        persist_dev_user_preferences(existing)
        return {
            "status": "ok",
            "avatar_url": _avatar_public_url(-1, png_bytes),
            "user_id": -1,
        }

    # Real user — store on the User row (BYTEA).
    _persist_avatar_bytes(target, png_bytes)
    db.add(target)
    await db.flush()
    return {
        "status": "ok",
        "avatar_url": target.avatar_url,
        "user_id": target.id,
    }


@router.delete("/{user_id}", status_code=200)
async def delete_avatar(
    user_id: int,
    principal: Principal = Depends(get_current_principal),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Remove a custom avatar and revert to the Keycloak-managed URL.

    Authorisation: a user can only delete their own avatar unless they
    have admin privileges. The SPA wires up the "Remove photo" link so
    it always targets the signed-in user's id, so the non-admin path
    is the only one exercised in production.
    """
    if user_id == -1 and (user.keycloak_sub or "").startswith("dev-"):
        # Dev-bypass user.
        path = _load_dev_user_avatar_path()
        if path is not None and path.exists():
            path.unlink()
        existing = _dev_user_payload() or {}
        existing["avatar_url"] = user.avatar_url  # restore original (Keycloak gravatar)
        persist_dev_user_preferences(existing)
        return {"status": "ok", "user_id": -1}

    if user_id != user.id and not principal.is_admin:
        raise HTTPException(status_code=403, detail="cannot delete another user's avatar")

    target = await _resolve_user(user, principal, db)
    if target is None or target.id != user_id:
        raise HTTPException(status_code=404, detail="user not found")

    # Clear the columns on the row.
    target.avatar_data = None
    target.avatar_mime = None
    target.avatar_url = None
    db.add(target)
    await db.flush()
    return {"status": "ok", "user_id": user_id}


@router.get("/{user_id}")
async def serve_avatar(
    user_id: int,
    principal: Principal = Depends(get_current_principal),  # noqa: ARG001
    user: User = Depends(current_user),  # noqa: ARG001
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Serve the avatar bytes for ``user_id``.

    Returns ``204 No Content`` when no custom avatar is set so the
    SPA's <img> tag can fall back to the Keycloak gravatar URL it
    already has in ``user.avatar_url`` without a network round-trip.
    The URL stored on the user row includes ``?v=<content hash>``, so a
    replacement photo is a different cache key. The bytes for a given
    hash never change, which is why the response can be cached privately
    for a day. Same-origin ``<img>`` requests send the auth cookie; the
    query string is ignored when looking up the row.
    """
    # Dev-bypass user lookup (no DB row).
    if str(user_id) == "-1" or user_id == -1:
        path = _load_dev_user_avatar_path()
        if path is None or not path.exists():
            return Response(status_code=204)
        return Response(
            content=path.read_bytes(),
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=86400"},
        )

    # Real user — pull bytes off the User row.
    res = await db.execute(select(User).where(User.id == user_id))
    target = res.scalar_one_or_none()
    if target is None or not target.avatar_data:
        return Response(status_code=204)
    return Response(
        content=bytes(target.avatar_data),
        media_type=target.avatar_mime or DEFAULT_AVATAR_MIME,
        headers={"Cache-Control": "private, max-age=86400"},
    )


# ---------------------------------------------------------------------------
# POST /api/profile/avatar/url  (Gravatar / external URL mode)
# ---------------------------------------------------------------------------


class _AvatarUrlPayload(BaseModel):
    """Request body for the URL-mode avatar endpoint.

    ``url`` must be a public HTTPS URL pointing at a PNG / JPEG / WebP
    image (<=5 MiB). The server fetches it, re-encodes to a 256x256 PNG,
    and stores the result on the ``User`` row's ``avatar_data`` column.
    """

    url: str = Field(..., min_length=8, max_length=2048)


def _is_safe_public_url(raw: str) -> tuple[bool, str]:
    ip, reason = _resolve_public_ip(raw)
    return ip is not None, reason


def _resolve_public_ip(raw: str) -> tuple[str | None, str]:
    """Return (ip, reason): the checked public address to connect to, or None and why."""
    try:
        u = urlparse(raw)
        _ = u.port
    except ValueError:
        return None, "invalid url"
    if u.scheme not in ("https",):
        return None, "url must use https"
    host = (u.hostname or "").lower()
    if not host:
        return None, "url has no host"
    if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        return None, "url points at loopback"
    # Resolve and ensure the IP is public.
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return None, "host did not resolve"
    first: str | None = None
    for family, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return None, f"url resolves to non-public address {ip}"
        first = first or ip_str
    if first is None:
        return None, "host did not resolve"
    return first, ""


@router.post("/url", status_code=200)
async def upload_avatar_from_url(
    payload: _AvatarUrlPayload,
    principal: Principal = Depends(get_current_principal),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Fetch an image from a public URL and store it as the avatar.

    Authorisation: any authenticated user can set their own avatar. SSRF
    guard above rejects loopback / private IPs even when the hostname
    itself looks public.
    """
    ip, reason = _resolve_public_ip(payload.url)
    if ip is None:
        raise HTTPException(status_code=400, detail=f"refused: {reason}")

    target = urlparse(payload.url)
    host = target.hostname or ""
    ip_host = f"[{ip}]" if ":" in ip else ip
    pinned = target._replace(netloc=f"{ip_host}:{target.port}" if target.port else ip_host).geturl()
    timeout = httpx.Timeout(10.0, connect=5.0)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            r = await client.get(
                pinned,
                headers={"User-Agent": "fast2dev-control-plane/1", "Host": target.netloc.rsplit("@", 1)[-1]},
                extensions={"sni_hostname": host},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="could not fetch the image") from exc
    if r.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"upstream returned {r.status_code}",
        )
    if len(r.content) > MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"image too large (>{MAX_BYTES // (1024 * 1024)} MiB)",
        )

    try:
        png_bytes = _validate_and_reencode(r.content)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="could not decode the image") from exc

    target = await _resolve_user(user, principal, db)
    if target is None:
        path = _load_dev_user_avatar_path()
        path.write_bytes(png_bytes)
        existing = _dev_user_payload() or {}
        existing["avatar_url"] = _avatar_public_url(-1, png_bytes)
        persist_dev_user_preferences(existing)
        return {
            "status": "ok",
            "avatar_url": _avatar_public_url(-1, png_bytes),
            "user_id": -1,
        }

    # Real user — store on the User row (BYTEA).
    _persist_avatar_bytes(target, png_bytes)
    db.add(target)
    await db.flush()
    return {
        "status": "ok",
        "avatar_url": target.avatar_url,
        "user_id": target.id,
    }