"""Custom branding router — Admin → Appearance.

Lets an administrator replace the default fast2.dev logos with their own
company logo. Two slots:

  * ``vertical``    — rendered on the SPA login page and on the Keycloak
                      login page (the realm "HTML Display name" points here).
  * ``horizontal``  — rendered in the app sidebar header.

Fallback rules (applied server-side so the Keycloak snippet URL follows
them too): when only one slot is uploaded it is served for BOTH slots.
When neither is uploaded the logo endpoints 404 and the SPA renders the
bundled fast2.dev assets (with their light / dark variants). With
``?fallback=default`` they redirect to the bundled dark-background logo
instead, so the Keycloak login page (which points at the vertical slot)
always has an image and follows uploads without any Keycloak change.

Routes
------
  * ``GET    /api/branding``               public — which logos exist
  * ``GET    /api/branding/logo/{slot}``   public — effective image bytes
  * ``POST   /api/branding/logo/{slot}``   admin  — multipart upload
  * ``DELETE /api/branding/logo/{slot}``   admin  — remove one slot
  * ``DELETE /api/branding``               admin  — reset to fast2.dev default

The two GETs are unauthenticated because the login page renders before
the user has a session.

Validation
----------
Same format / size rules as the profile avatar (``app/routers/avatar.py``:
PNG / JPEG / WebP, <=5 MiB) plus SVG. Raster images are decoded and
re-encoded through Pillow in their own format (aspect ratio kept, longest
side capped at ``MAX_DIM``) so polyglot payloads never reach the browser.
SVGs are parsed and stripped of scripts, event handlers, foreign content
and non-local links, and every logo response carries a sandboxing CSP so
even a direct navigation to the SVG URL cannot execute script.

Storage
-------
``control_plane.branding_logos`` (``app/models/branding.py``), one row
per slot, image bytes base64-encoded in ``data_b64``.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from io import BytesIO
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from PIL import Image, UnidentifiedImageError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.db import get_db
from app.models.branding import BrandingLogo
from app.routers.avatar import ALLOWED_MIME as AVATAR_ALLOWED_MIME
from app.routers.avatar import MAX_BYTES
from app.security.keycloak import Principal, require_admin

logger = logging.getLogger("control_plane.branding")

router = APIRouter(prefix="/api/branding", tags=["branding"])

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

Slot = Literal["vertical", "horizontal"]
SLOTS: tuple[str, ...] = ("vertical", "horizontal")

SVG_MIME = "image/svg+xml"
ALLOWED_MIME = AVATAR_ALLOWED_MIME | {SVG_MIME}
# Logos keep their aspect ratio; only oversized uploads are downscaled.
MAX_DIM = 2048  # px, longest side
_PIL_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
_EXTENSIONS = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    SVG_MIME: "svg",
}

# Unversioned URLs (the Keycloak snippet) revalidate quickly via ETag;
# ``?v=<version>`` URLs (what the SPA uses) never change content.
CACHE_UNVERSIONED = "public, max-age=60"
CACHE_VERSIONED = "public, max-age=31536000, immutable"
# Applied to every logo response. ``sandbox`` + ``default-src 'none'``
# neuters script even if an SVG is opened directly as a document.
DEFAULT_LOGOS = {
    "vertical": "/logo-vertical-dark.png",
    "horizontal": "/logo-horizontal-dark-bg.png",
}
LOGO_CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox"

_SVG_NS = "http://www.w3.org/2000/svg"
_XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", _SVG_NS)
ET.register_namespace("xlink", _XLINK_NS)

_SVG_FORBIDDEN_TAGS = {
    "script",
    "foreignobject",
    "iframe",
    "embed",
    "object",
    "audio",
    "video",
    "canvas",
    "handler",
    "listener",
}
_SVG_ANIMATION_TAGS = {"set", "animate", "animatemotion", "animatetransform"}
_SVG_SAFE_DATA_HREF = (
    "data:image/png",
    "data:image/jpeg",
    "data:image/jpg",
    "data:image/gif",
    "data:image/webp",
)
_SVG_UNSAFE_CSS = ("javascript:", "expression(", "@import", "url(http", "url(//")


# ---------------------------------------------------------------------------
# Fallback + serialisation helpers
# ---------------------------------------------------------------------------


def effective_slot(slot: str, available: set[str]) -> Optional[str]:
    """Return the slot whose image should be served for ``slot``.

    The requested slot wins; otherwise the other uploaded slot is used so
    a single logo shows up everywhere. ``None`` means "use the default
    fast2.dev logo".
    """
    if slot in available:
        return slot
    for other in SLOTS:
        if other != slot and other in available:
            return other
    return None


def _logo_url(slot: str, version: str | None = None) -> str:
    url = f"/api/branding/logo/{slot}"
    return f"{url}?v={version}" if version else url


def _serialise_logo(row: BrandingLogo) -> dict[str, Any]:
    return {
        "mime": row.mime,
        "version": row.version,
        "size_bytes": int(row.size_bytes or 0),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def _load_logos(db: AsyncSession) -> dict[str, BrandingLogo]:
    """Metadata for every uploaded slot (``data_b64`` stays deferred)."""
    rows: dict[str, BrandingLogo] = {}
    for slot in SLOTS:
        row = await db.get(BrandingLogo, slot)
        if row is not None:
            rows[slot] = row
    return rows


def _branding_state(rows: dict[str, BrandingLogo]) -> dict[str, Any]:
    """Wire format of ``GET /api/branding`` (also returned by writes)."""
    available = set(rows)
    effective: dict[str, Optional[str]] = {}
    for slot in SLOTS:
        source = effective_slot(slot, available)
        effective[slot] = _logo_url(slot, rows[source].version) if source else None
    return {
        "custom": bool(rows),
        "logos": {
            slot: (_serialise_logo(rows[slot]) if slot in rows else None)
            for slot in SLOTS
        },
        "effective": effective,
    }


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _reencode_raster(raw: bytes) -> tuple[bytes, str]:
    """Decode PNG / JPEG / WebP and re-encode it in the same format.

    Mirrors ``avatar._validate_and_reencode`` (decode, then force a full
    re-render) but keeps the aspect ratio — logos are not avatars.
    """
    try:
        with Image.open(BytesIO(raw)) as img:
            fmt = img.format or ""
            if fmt not in _PIL_FORMATS:
                raise HTTPException(
                    status_code=400,
                    detail="not a valid PNG / JPEG / WebP / SVG image",
                )
            img.load()
            if max(img.size) > MAX_DIM:
                img.thumbnail((MAX_DIM, MAX_DIM), Image.LANCZOS)
            buf = BytesIO()
            if fmt == "JPEG":
                if img.mode not in {"RGB", "L"}:
                    img = img.convert("RGB")
                img.save(buf, format="JPEG", quality=90, optimize=True)
            elif fmt == "WEBP":
                if img.mode not in {"RGB", "RGBA"}:
                    img = img.convert("RGBA")
                img.save(buf, format="WEBP", quality=90)
            else:
                if img.mode not in {"RGB", "RGBA", "L", "LA", "P"}:
                    img = img.convert("RGBA")
                img.save(buf, format="PNG", optimize=True)
            return buf.getvalue(), _PIL_FORMATS[fmt]
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        logger.info("logo upload rejected: %s", exc)
        raise HTTPException(
            status_code=400,
            detail="not a valid PNG / JPEG / WebP / SVG image",
        ) from exc
    except Image.DecompressionBombError as exc:
        logger.warning("logo decompression bomb: %s", exc)
        raise HTTPException(
            status_code=400,
            detail="image too large to process safely",
        ) from exc


def _local_name(name: str) -> str:
    return name.rsplit("}", 1)[-1].lower()


def _is_forbidden_svg_element(el: ET.Element) -> bool:
    tag = _local_name(el.tag) if isinstance(el.tag, str) else ""
    if tag in _SVG_FORBIDDEN_TAGS:
        return True
    if tag in _SVG_ANIMATION_TAGS:
        target = (el.get("attributeName") or "").strip().lower()
        return target.startswith("on") or target.endswith("href")
    if tag == "style":
        css = (el.text or "").lower()
        return any(token in css for token in _SVG_UNSAFE_CSS)
    return False


def _clean_svg_attributes(el: ET.Element) -> None:
    for key in list(el.attrib):
        name = _local_name(key)
        value = (el.attrib[key] or "").strip().lower()
        if name.startswith("on"):
            del el.attrib[key]
        elif name == "href" and not (
            value.startswith("#") or value.startswith(_SVG_SAFE_DATA_HREF)
        ):
            del el.attrib[key]
        elif name == "style" and any(token in value for token in _SVG_UNSAFE_CSS):
            del el.attrib[key]


def sanitize_svg(raw: bytes) -> bytes:
    """Parse ``raw`` as SVG and return a script-free re-serialisation.

    DTDs are refused outright (no entity expansion / XXE surface).
    Comments and processing instructions are dropped by the parser.
    """
    head = raw[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in raw.upper():
        raise HTTPException(status_code=400, detail="SVG must not contain a DOCTYPE")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        logger.info("svg upload rejected: %s", exc)
        raise HTTPException(status_code=400, detail="not a valid SVG image") from exc
    if root.tag != f"{{{_SVG_NS}}}svg":
        raise HTTPException(
            status_code=400,
            detail=f'SVG root must be <svg xmlns="{_SVG_NS}">',
        )
    for el in list(root.iter()):
        for child in list(el):
            if _is_forbidden_svg_element(child):
                el.remove(child)
        _clean_svg_attributes(el)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def validate_logo(raw: bytes, content_type: str) -> tuple[bytes, str]:
    """Return ``(bytes, mime)`` ready to store, or raise HTTP 4xx."""
    ctype = (content_type or "").lower()
    if ctype not in ALLOWED_MIME:
        raise HTTPException(
            status_code=415,
            detail=f"unsupported content-type {ctype!r}; expected one of {sorted(ALLOWED_MIME)}",
        )
    if not raw:
        raise HTTPException(status_code=400, detail="empty file")
    if len(raw) > MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"image too large (>{MAX_BYTES // (1024 * 1024)} MiB)",
        )
    if ctype == SVG_MIME:
        return sanitize_svg(raw), SVG_MIME
    return _reencode_raster(raw)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("")
async def get_branding(
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Public: which custom logos exist + the effective URL per slot."""
    # Tiny payload; always revalidate so a new upload is picked up on the
    # next page load. The image URLs it points at are the cached part.
    response.headers["Cache-Control"] = "no-cache"
    return _branding_state(await _load_logos(db))


@router.get("/logo/{slot}")
async def serve_logo(
    slot: Slot,
    request: Request,
    v: Optional[str] = None,
    fallback: Optional[Literal["default"]] = None,
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Public: effective logo bytes for ``slot`` (with fallback).

    404 when no custom logo exists — the SPA then shows the bundled
    fast2.dev assets. With ``fallback=default`` it redirects to the bundled
    dark-background logo instead (used by the Keycloak login page).
    """
    rows = await _load_logos(db)
    source = effective_slot(slot, set(rows))
    if source is None:
        if fallback == "default":
            return RedirectResponse(
                DEFAULT_LOGOS[slot],
                status_code=307,
                headers={"Cache-Control": CACHE_UNVERSIONED},
            )
        raise HTTPException(status_code=404, detail="no custom logo uploaded")
    row = rows[source]
    etag = f'"{row.version}"'
    headers = {
        "Cache-Control": CACHE_VERSIONED if v == row.version else CACHE_UNVERSIONED,
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": LOGO_CSP,
        # Keycloak renders the vertical logo from its own origin.
        "Cross-Origin-Resource-Policy": "cross-origin",
        "Content-Disposition": f'inline; filename="logo-{slot}.{_EXTENSIONS.get(row.mime, "bin")}"',
    }
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    full = await db.get(
        BrandingLogo,
        source,
        options=[undefer(BrandingLogo.data_b64)],
        populate_existing=True,
    )
    if full is None:
        raise HTTPException(status_code=404, detail="no custom logo uploaded")
    return Response(
        content=base64.b64decode(full.data_b64),
        media_type=full.mime,
        headers=headers,
    )


@router.post("/logo/{slot}")
async def upload_logo(
    slot: Slot,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: upload / replace the logo for ``slot``."""
    raw = await file.read()
    data, mime = validate_logo(raw, file.content_type or "")

    row = await db.get(BrandingLogo, slot)
    if row is None:
        row = BrandingLogo(slot=slot)
        db.add(row)
    row.data_b64 = base64.b64encode(data).decode("ascii")
    row.mime = mime
    row.version = hashlib.sha256(data).hexdigest()[:12]
    row.size_bytes = len(data)
    row.updated_at = datetime.now(timezone.utc)
    row.updated_by = admin.username
    await db.commit()
    logger.info("branding logo %s uploaded by %s (%s, %d bytes)", slot, admin.username, mime, len(data))
    return _branding_state(await _load_logos(db))


@router.delete("/logo/{slot}")
async def delete_logo(
    slot: Slot,
    db: AsyncSession = Depends(get_db),
    admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: remove the custom logo for one slot."""
    row = await db.get(BrandingLogo, slot)
    if row is not None:
        await db.delete(row)
        await db.commit()
        logger.info("branding logo %s removed by %s", slot, admin.username)
    return _branding_state(await _load_logos(db))


@router.delete("")
async def reset_branding(
    db: AsyncSession = Depends(get_db),
    admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Admin-only: remove every custom logo (back to fast2.dev default)."""
    for row in (await _load_logos(db)).values():
        await db.delete(row)
    await db.commit()
    logger.info("branding reset to default by %s", admin.username)
    return _branding_state({})
