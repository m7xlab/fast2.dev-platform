"""ORM models package.

Re-exports every model so ``alembic/env.py`` only needs to ``import app.models``.
"""
from app.models.user import User  # noqa: F401
from app.models.audit import AuditLog  # noqa: F401
from app.models.access import UserGroup, ResourceAccess  # noqa: F401
from app.models.quality import QualityProject, QualityRun  # noqa: F401
from app.models.catalog import CatalogProject, CatalogBuild  # noqa: F401
# Administrator panel: module registry + iframe-site CRUD
# back the ``/api/modules`` and ``/api/iframe-sites`` endpoints.
from app.models.modules import (  # noqa: F401
    Module,
    ModuleOverride,
    BuiltinLinkOverride,
    IframeSite,
    NavSection,
)
# Admin feature flags live in a Postgres table
# (``control_plane.admin_feature_flags``) so toggles survive pod
# restarts and stay consistent across replicas.
from app.models.feature_flags import AdminFeatureFlag  # noqa: F401
from app.models.streaming import StreamingPipeline  # noqa: F401
# Admin → Appearance — custom company logos (vertical / horizontal)
# stored as base64 in ``control_plane.branding_logos``.
from app.models.branding import BrandingLogo  # noqa: F401
# dbt Project Management Phase 2 — staged config drafts persist across
# pod restarts (mirror of the in-memory draft cache).
from app.models.dbt_draft import DbtDraft  # noqa: F401
# Editable descriptions for PRs opened from /dbt/manage.
from app.models.pr_templates import PrTemplate  # noqa: F401
# Data Quality notifications — global settings + sent-alert ledger.
from app.models.f2dq_notifications import F2dqNotificationSettings, F2dqSentAlert  # noqa: F401
from app.models.home import UserHomeLayout  # noqa: F401
# Stored facts and sync state behind the platform metrics.
from app.models.metric_facts import (  # noqa: F401
    AirflowDag,
    AirflowDagRunFact,
    AirflowTaskInstanceFact,
    CicdWorkflowFact,
    PlatformSyncState,
)
