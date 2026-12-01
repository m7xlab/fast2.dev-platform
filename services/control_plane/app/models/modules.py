"""Module registry and custom iframe-site models.

The control plane stores both the registry of *sidebar modules* and the
*custom iframe sites* the admin can configure on the ``/api/iframe-sites``
page. State lives in Postgres (this package's existing schema) so the
operator's choices survive pod restarts and rolling updates.

Why a new module instead of reusing ``app/routers/admin.py``'s JSON-file
store?
  * The JSON file is per-pod, ephemeral, and disappears with the
    container. It cannot survive a rolling update; the operator would
    have to re-flip every toggle after every deploy.
  * The new ``/api/modules`` endpoint is the source of truth that drives
    the SPA sidebar filter — a sidebar entry that flickers between
    enabled/disabled across pods is a serious usability regression.
  * The registry also needs per-module *insights* (a Lucide icon, a section
    label, an order), which would have inflated the JSON file into a
    shape that's nearly relational anyway.

Tables:

* ``modules`` — one row per sidebar / admin page module. The ``key``
  column is the stable identifier the SPA and admin panel refer to.
  ``default_enabled`` drives sidebar visibility when there's no
  matching row in ``module_overrides`` (for every user, including
  admins — so Modules toggles immediately hide/show left-nav entries).

* ``module_overrides`` — finer-grained enablement. A row with
  ``(key, role_or_group)`` flips the default for users that have that
  realm role OR Keycloak group path.

* ``iframe_sites`` — the admin-curated list of external iframe mounts.
  ``slug`` is the SPA URL fragment (``/i/<slug>``) the SPA mounts;
  ``name`` is the visible label; ``icon`` is a Lucide icon name;
  ``section`` groups entries under "Insights" / "External" / etc.
  ``enabled=False`` hides the site without deleting it.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, SCHEMA_NAME


class Module(Base):
    """Stable registry of sidebar modules.

    ``key`` is the primary key (no surrogate id) so the SPA / admin UI
    can flip / look up entries without juggling numeric IDs. The set of
    keys is fixed at deploy time — adding a new key requires either a
    migration or hitting ``POST /api/modules`` (admin-only) to insert
    a row, then the admin panel picks it up on next refresh.
    """

    __tablename__ = "modules"
    __table_args__ = (
        Index("ix_modules_section_order", "section", "sort_order"),
        {"schema": SCHEMA_NAME},
    )

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    section: Mapped[str] = mapped_column(String(64), nullable=False)
    icon: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    default_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Optional context that the SPA uses to derive the visible path.
    # For SPA routes this is `/admin` or `/dbt/init`; for iframe routes
    # this is `/data-replication`-style strings the SPA already maps.
    path: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # SPA grouping hint — ``"spa-route"`` / ``"iframe"`` / ``"external"``
    # drives how the SPA renders the entry (NavLink vs <iframe>).
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="spa-route"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class ModuleOverride(Base):
    """Per-role / per-group enablement override.

    An override *replaces* the module's ``default_enabled`` for any user
    who has the matching realm role OR a Keycloak group path that ends
    with ``role_or_group``. Admin users are NEVER subject to overrides —
    they always see every module.
    """

    __tablename__ = "module_overrides"
    __table_args__ = (
        UniqueConstraint("module_key", "role_or_group", name="uq_module_override"),
        Index("ix_module_overrides_key", "module_key"),
        {"schema": SCHEMA_NAME},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    module_key: Mapped[str] = mapped_column(
        String(64),
        ForeignKey(f"{SCHEMA_NAME}.modules.key", ondelete="CASCADE"),
        nullable=False,
    )
    role_or_group: Mapped[str] = mapped_column(String(255), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class NavSection(Base):
    """Sidebar section the admin can place iframe sites into.

    Seeded with the five built-in sections (Workspace, Platform, Insights,
    Operations, External). Admins may ``POST /api/nav-sections`` to add
    more. ``key`` is the stable slug stored on ``iframe_sites.section``;
    ``label`` is the human-readable sidebar header.

    ``link_mode``:
      * ``iframe``  — sites open in-app at ``/i/<slug>`` (default).
      * ``external`` — sites are bookmarks that open the URL in a new
        browser tab. Only the seeded External section uses this; admin-
        created sections default to ``iframe``.
    """

    __tablename__ = "nav_sections"
    __table_args__ = (
        Index("ix_nav_sections_sort_order", "sort_order"),
        {"schema": SCHEMA_NAME},
    )

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="100"
    )
    # ``iframe`` | ``external`` — see class docstring.
    link_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="iframe"
    )
    # Built-in seed rows are ``system=True`` so the admin UI can refuse
    # hard-delete of the five default sections (they can still be renamed).
    system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    icon: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class IframeSite(Base):
    """Admin-curated iframe / bookmark site for the left sidebar.

    ``slug`` is the canonical SPA URL fragment (``/i/<slug>``); it's the
    public identifier the SPA mounts for in-app iframe sites. Renaming
    it is supported by DELETE+POST (we never UPDATE the slug because it
    would break outbound links).

    ``icon`` is a Lucide icon name (admin picks from a fixed allow-list
    in the SPA UI). ``section`` is a ``nav_sections.key`` (defaults to
    ``"insights"``) so the site appears under the chosen sidebar group —
    Platform, Insights, Operations, Workspace, External, or any
    admin-created section.

    When the target section's ``link_mode`` is ``external``, the SPA
    treats the row as a new-tab bookmark (never an in-app iframe).

    ``enabled=False`` hides the site from the sidebar without deleting
    it — useful when the upstream service is temporarily down.
    """

    __tablename__ = "iframe_sites"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_iframe_sites_slug"),
        Index("ix_iframe_sites_section", "section"),
        {"schema": SCHEMA_NAME},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    icon: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    hint: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    section: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="insights"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    # RBAC. List of Keycloak group paths the user must belong
    # to (case-insensitive endswith) to see this site in
    # /api/insights/specs. Empty list = visible to everyone (subject to
    # the section-based gate). Stored as JSONB so we can index it with
    # a GIN index in production. Defaults to ``[]`` at the DB level.
    required_groups: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class BuiltinLinkOverride(Base):
    """Admin URL override for an overridable built-in external link."""

    __tablename__ = "builtin_link_overrides"
    __table_args__ = ({"schema": SCHEMA_NAME},)

    path: Mapped[str] = mapped_column(String(128), primary_key=True)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    updated_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
