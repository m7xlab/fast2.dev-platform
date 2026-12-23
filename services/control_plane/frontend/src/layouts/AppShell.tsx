import { useEffect, useMemo, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  LayoutDashboard,
  User,
  ChevronLeft,
  ChevronRight,
  Search,
  Sparkles,
  Database,
  ShieldCheck,
  BarChart3,
  Workflow,
  Wrench,
  GitBranch,
  GitMerge,
  Server,
  LineChart,
  Activity,
  HardDrive,
  Cloud,
  BookOpen,
  Container,
  ExternalLink,
  AlertTriangle,
  Star,
  Waves,
  type LucideIcon,
} from "lucide-react";
import { HorizontalLockup } from "@/components/Logo";
import { AvatarMenu } from "@/components/AvatarMenu";
import { VersionBadge } from "@/components/VersionBadge";
import { IframePill, type IframePillSpec } from "@/components/IframePill";
import { ToastViewport } from "@/components/Toast";
import { api } from "@/lib/api";
import { useAuth } from "@/stores/auth";
import { useUi } from "@/stores/ui";
import { cn } from "@/lib/utils";

interface NavItem {
  to: string;
  icon: LucideIcon;
  label: string;
  /** Short secondary line under the label (sidebar expanded only). */
  hint?: string;
  /** When true, render the link as an external anchor opening in a new tab. */
  external?: boolean;
  /** Optional child routes — render a collapsible sub-group under this item. */
  children?: { to: string; label: string }[];
  /** Admin-only visibility for this nav item. */
  adminOnly?: boolean;
  /** Module gate. Items are hidden when ``moduleKey`` is set
   * AND the corresponding row in /api/modules returns ``enabled=false``.
   * Applies to every user (including admins) so Modules admin toggles
   * immediately hide/show the matching left-nav entry. */
  moduleKey?: string;
  /** Hidden until ``/api/modules`` reports the module as enabled (opt-in platform services). */
  moduleOptIn?: boolean;
  /** RBAC. List of Keycloak group paths the user must belong
   * to (case-insensitive endswith) to see this item. Empty/undefined
   * = visible to all authenticated users. */
  requiredGroups?: string[];
}

interface NavGroup {
  label: string;
  /** Optional icon for the group header. */
  icon?: LucideIcon;
  items: NavItem[];
}


/** Absolute URLs for built-in External sidebar entries.
 * Used as href for ``<a target="_blank">`` — never SPA paths like
 * ``/bigquery``, which would open a control-plane page that then
 * window.open()'s the real destination (double navigation).
 * Values mirror ``app/routers/iframes.py`` defaults; live values from
 * ``/api/iframes/specs`` override when available. */
const EXTERNAL_DEFAULT_URLS: Record<string, string> = {
  "/data-repository": "https://github.com",
};

function gitProviderLabel(href: string): string | null {
  let host = "";
  try {
    host = new URL(href).hostname.toLowerCase();
  } catch {
    return null;
  }
  if (host.includes("github")) return "GitHub";
  if (host.includes("gitlab")) return "GitLab";
  if (host.includes("bitbucket")) return "Bitbucket";
  if (host.includes("gitea")) return "Gitea";
  return null;
}

function resolveExternalHref(
  spaPath: string,
  specs: { path: string; base_url?: string; external?: boolean }[] | undefined,
): string {
  const fromApi = specs?.find((s) => s.path === spaPath && s.external)?.base_url;
  if (fromApi && /^https?:\/\//i.test(fromApi)) return fromApi;
  const fallback = EXTERNAL_DEFAULT_URLS[spaPath];
  if (fallback) return fallback;
  // Last resort: if already absolute, keep it; otherwise leave as-is.
  return spaPath;
}

/* --------------------------------------------------------------------------
 * Sidebar nav — modernized from the legacy 17 items into 5 semantic groups.
 * Items marked ``external: true`` open in a new tab (cannot be safely embedded).
 * Items without ``external`` are mounted as iframes inside the SPA via the
 * ``IframePage`` route, which resolves the base URL from /api/iframes/specs.
 * ------------------------------------------------------------------------ */
const NAV: NavGroup[] = [
  {
    label: "Workspace",
    icon: User,
    items: [
      // Profile + Configuration live in the avatar menu.
      // Only Home stays here; the Workspace group is otherwise empty.
      { to: "/", icon: LayoutDashboard, label: "Home", hint: "Platform overview", moduleKey: "home" },
      // Administrator panel, admin-only.
      { to: "/admin", icon: ShieldCheck, label: "Administrator panel", hint: "Modules · dbt ops · Vault / Keycloak", adminOnly: true },
    ],
  },
  {
    label: "Platform",
    icon: Workflow,
    items: [
      { to: "/dbt/init", icon: Sparkles, label: "Data Project Initialization", hint: "Scaffold a new dbt project", moduleKey: "dbt-init", requiredGroups: ["Data Platform Services/Data_Project_Initialization"] },
      { to: "/dbt/manage", icon: Workflow, label: "Data Project Management", hint: "Existing dbt projects", moduleKey: "dbt-projects", requiredGroups: ["Data Platform Services/Data_Project_Management"] },
      { to: "/stats", icon: BarChart3, label: "Data Platform Stats", hint: "Warehouse activity & FinOps", moduleKey: "stats", requiredGroups: ["Data Platform Services/Data_Platform_Stats"] },
      { to: "/data-streaming/init", icon: Waves, label: "Data Streaming Initialization", hint: "Stream database changes into the warehouse", moduleKey: "streaming-init", moduleOptIn: true, requiredGroups: ["Data Platform Services/Data_Streaming"] },
    ],
  },
  {
    label: "Insights",
    icon: LineChart,
    items: [
      { to: "/data-replication", icon: GitMerge, label: "Data Replication", hint: "Sources into the platform", moduleKey: "replication", requiredGroups: ["Data Platform Services/Data_Replication"] },
      { to: "/data-streaming", icon: Waves, label: "Data Streaming", hint: "Change data capture engine", moduleKey: "streaming", moduleOptIn: true, requiredGroups: ["Data Platform Services/Data_Streaming"] },
      { to: "/data-modeling", icon: BookOpen, label: "Data Modeling", hint: "Browser-based dbt IDE", moduleKey: "modeling", requiredGroups: ["Data Platform Services/Data_Manipulation"] },
      { to: "/data-orchestration", icon: Activity, label: "Data Orchestrator", hint: "Schedule and monitor pipelines", moduleKey: "orchestration", requiredGroups: ["Data Platform Services/Data_Orchestration"] },
      // f2dq dual-mount. /f2dq is the canonical URL the picker
      // and detail pages live under. /data-quality remains a working
      // legacy alias via the App.tsx dual-mount block. The sidebar
      // label stays "Data Quality" (generic) so the user-facing copy
      // doesn't change.
      { to: "/f2dq", icon: ShieldCheck, label: "Data Quality", hint: "Freshness & anomalies", moduleKey: "quality", requiredGroups: ["Data Platform Services/Data_Quality"] },
      // f2dc dual-mount. /f2dc is the canonical URL the picker
      // and detail pages live under. /data-catalog remains a working
      // legacy alias via the App.tsx dual-mount block. The sidebar label
      // stays "Data Catalog" (generic) so the user-facing copy doesn't
      // change. The icon (Database) is unchanged.
      { to: "/f2dc", icon: Database, label: "Data Catalog", hint: "Model docs & lineage", moduleKey: "catalog", requiredGroups: ["Data Platform Services/Data_Catalog"] },
      { to: "/data-governance", icon: GitBranch, label: "Data Governance", hint: "Glossary & ownership", moduleKey: "governance", requiredGroups: ["Data Platform Services/Data_Governance"] },
      { to: "/data-analysis", icon: LineChart, label: "Data Analysis", hint: "BI dashboards", moduleKey: "analysis", requiredGroups: ["Data Platform Services/Data_Analysis"] },
    ],
  },
  {
    label: "Operations",
    icon: Server,
    items: [
      { to: "/data-platform-monitoring", icon: Activity, label: "Data Observability", hint: "Platform health and alerts", moduleKey: "monitoring", requiredGroups: ["Data Platform Services/Platform_Monitoring"] },
      { to: "/data-platform-storage", icon: HardDrive, label: "Platform Storage", hint: "RustFS / S3", moduleKey: "storage", requiredGroups: ["Data Platform Services/Data_Platform"] },
      { to: "/data-platform-workflows", icon: Container, label: "Pipeline Orchestration", hint: "Argo Workflows — CI/CD and declarative batch jobs", moduleKey: "workflows", requiredGroups: ["Data Platform Services/Data_Platform"] },
    ],
  },
  {
    label: "External",
    icon: Cloud,
    items: [
      { to: "/data-repository", icon: GitBranch, label: "Data Repository", hint: "Git", external: true, moduleKey: "repo", requiredGroups: ["Data Platform Services/Data_Platform"] },
      { to: "/bigquery", icon: Database, label: "Data Warehouse", hint: "Warehouse console", external: true, moduleKey: "bigquery", requiredGroups: ["Data Platform Services/Data_Platform_Stats"] },
      { to: "/google-cloud", icon: Cloud, label: "Google Cloud", hint: "GCP", external: true, moduleKey: "gcp", requiredGroups: ["Data Platform Services/Data_Platform"] },
      // Vault removed from the user-facing sidebar. Vault is now
      // admin-only and lives inside /admin/vault (see Admin.tsx).
    ],
  },
];

/** All sidebar entries flattened — used by the Cmd+K search modal. */
function flattenNav(): SearchEntry[] {
  const out: SearchEntry[] = [];
  for (const g of NAV) {
    for (const it of g.items) {
      out.push({ to: it.to, label: it.label, hint: it.hint, external: it.external, icon: it.icon, group: g.label });
    }
  }
  return out;
}

/** Map live custom iframe specs into Cmd+K search entries.
 * Reads whatever ``/api/insights/specs`` returned (same source as the
 * sidebar) — never a hardcoded slug list. Disabled sites are omitted. */
function customInsightsToSearchEntries(specs: InsightsSpec[]): SearchEntry[] {
  return specs
    .filter((s) => s.source === "custom" && s.enabled !== false)
    .map((s) => ({
      to: s.external ? s.base_url || s.path : s.path,
      label: s.title,
      hint: s.hint ?? undefined,
      external: s.external,
      icon: lucideIconFor(s.icon),
      group: s.group || "Insights",
    }));
}

/** Lucide icon string → component lookup used for custom iframe sites.
 * The /api/insights/specs endpoint returns the icon as a string; the
 * sidebar uses this lookup to render the matching component. Falls
 * back to ``Star`` so a misconfigured site can never crash the SPA. */
const LUCIDE_BY_NAME: Record<string, LucideIcon> = {
  Activity,
  AlertTriangle,
  BarChart3,
  BookOpen,
  Cloud,
  Container,
  Database,
  ExternalLink,
  GitBranch,
  GitMerge,
  HardDrive,
  LayoutDashboard,
  LineChart,
  Search,
  Server,
  ShieldCheck,
  Sparkles,
  Star,
  Waves,
  User,
  Workflow,
  Wrench,
};

/** Resolve a Lucide icon by name. */
function lucideIconFor(name: string | null | undefined): LucideIcon {
  if (!name) return Star;
  return LUCIDE_BY_NAME[name] ?? Star;
}

/** Custom iframe / bookmark site as returned by ``/api/insights/specs``. */
interface InsightsSpec {
  path: string;
  title: string;
  group: string;
  /** Stable nav_sections.key (e.g. platform, insights, external). */
  section?: string | null;
  base_url: string;
  hint: string | null;
  external: boolean;
  module_key: string | null;
  source: "built-in" | "custom";
  order: number;
  icon: string | null;
  /** RBAC — Keycloak group paths required to see this spec. */
  required_groups?: string[];
  /** When false the site is hidden from menu and Cmd+K search. */
  enabled?: boolean;
}

interface NavSectionRow {
  key: string;
  label: string;
  sort_order: number;
  link_mode: string;
  system: boolean;
  icon: string | null;
}

type SearchEntry = {
  to: string;
  label: string;
  hint?: string;
  external?: boolean;
  icon: LucideIcon;
  group: string;
};

/** Derive a human-readable page title from the current pathname. */
function useBreadcrumb(): string {
  const { pathname } = useLocation();
  for (const group of NAV) {
    for (const item of group.items) {
      if (pathname === item.to) return item.label;
      const child = item.children?.find((c) => pathname === c.to);
      if (child) return `${item.label} / ${child.label}`;
    }
  }
  if (pathname.startsWith("/profile")) return "Profile";
  if (pathname.startsWith("/configuration")) return "Configuration";
  if (pathname.startsWith("/dbt")) return "Data Project Management";
  if (pathname.startsWith("/data-catalog")) return "Data Catalog";
  // f2dc dual-mount. Match /f2dc first (canonical), then
  // /data-catalog (legacy alias). Both render the "Data Catalog" crumb.
  if (pathname.startsWith("/f2dc")) return "Data Catalog";
  // f2dq dual-mount. Match /f2dq first (canonical), then
  // /data-quality (legacy alias). Both render the "Data Quality"
  // crumb.
  if (pathname.startsWith("/f2dq")) return "Data Quality";
  if (pathname.startsWith("/data-quality")) return "Data Quality";
  if (pathname.startsWith("/stats")) return "Statistics";
  if (pathname.startsWith("/data-streaming")) return "Data Streaming";
  if (pathname.startsWith("/integrations")) return "Integrations";
  return "fast2.dev";
}

export function AppShell() {
  const { user } = useAuth();
  const { sidebarCollapsed, toggleSidebar, authBypass, appEnv } = useUi();
  const [searchOpen, setSearchOpen] = useState(false);
  const breadcrumb = useBreadcrumb();
  const { pathname } = useLocation();

  // Module registry. The sidebar filter is the single source
  // of truth for which nav items to show: any NAV (or custom Insights)
  // entry with a ``moduleKey`` is hidden when ``/api/modules`` reports
  // ``enabled === false``. Applies to admins too so a Modules toggle
  // immediately removes the matching left-nav button. We poll every 60s
  // so flips also propagate to other open sessions without a hard refresh.
  const modulesQuery = useQuery({
    queryKey: ["modules-effective"],
    queryFn: () =>
      api.get<{ items: { key: string; enabled: boolean }[] }>("/api/modules"),
    staleTime: 30 * 1000,
    refetchInterval: 60 * 1000,
    retry: false,
  });
  const moduleEnabled = useMemo(() => {
    const m = new Map<string, boolean>();
    for (const row of modulesQuery.data?.items ?? []) {
      m.set(row.key, row.enabled);
    }
    return m;
  }, [modulesQuery.data]);

  // Custom iframe sites from /api/insights/specs. We merge
  // these into the "Insights" sidebar group. The endpoint also returns
  // built-in iframe specs (same shape as /api/iframes/specs) but we
  // only render the ``source === "custom"`` rows here — built-ins are
  // already statically listed in NAV above. Built-ins mount as iframes
  // via IframePage at their canonical /path.
  const insightsQuery = useQuery({
    queryKey: ["insights-specs"],
    queryFn: () => api.get<InsightsSpec[]>("/api/insights/specs"),
    staleTime: 5 * 60 * 1000,
  });
  // Enabled custom sites only — disabled rows stay hidden from menu and
  // Cmd+K even for admins (admin CRUD uses /api/iframe-sites).
  const customInsights = useMemo(
    () =>
      (insightsQuery.data ?? []).filter(
        (s) => s.source === "custom" && s.enabled !== false,
      ),
    [insightsQuery.data],
  );

  const navSectionsQuery = useQuery({
    queryKey: ["nav-sections"],
    queryFn: () =>
      api.get<{ items: NavSectionRow[] }>("/api/nav-sections"),
    staleTime: 5 * 60 * 1000,
  });
  const navSections = navSectionsQuery.data?.items ?? [];

  /** Whether this nav item passes the module-gate filter.
   * Missing/loading data defaults to "visible" so the SPA never blanks
   * the sidebar during a slow first paint. */
  const moduleAllowed = (key: string | undefined, optIn = false) => {
    if (!key) return true;
    if (modulesQuery.isPending) return false;
    const v = moduleEnabled.get(key);
    if (optIn) return v === true;
    // When the registry hasn't loaded yet we keep the previous behaviour
    // (everything visible) so the SPA doesn't flicker empty on reload.
    return v === undefined ? true : v;
  };

  // RBAC. Items whose ``requiredGroups`` list is non-empty are
  // hidden unless the user belongs to at least one of the listed
  // Keycloak groups (case-insensitive endswith). Admins see everything
  // regardless of group membership.
  const groupsAllowed = (required: string[] | undefined) => {
    if (!required || required.length === 0) return true;
    if (user?.is_admin) return true;
    const userGroups = user?.groups ?? [];
    return required.some((rawGroup) => {
      const needle = rawGroup.replace(/^\//, "").toLowerCase();
      return userGroups.some((rawUserGroup) => {
        const norm = rawUserGroup.replace(/^\//, "").toLowerCase();
        return norm === needle || norm.endsWith("/" + needle);
      });
    });
  };

  // Hoisted from IframePage so the pill can live INSIDE the topbar.
  // Resolves the spec matching the current pathname; the spec drives the
  // pill's title, hint, and base URL. /api/iframes/specs is shared with
  // IframePage (same query key) so both stay in lock-step via react-query.
  const iframeSpecs = useQuery({
    queryKey: ["iframe-specs"],
    queryFn: () => api.get<IframePillSpec[]>("/api/iframes/specs"),
    staleTime: 5 * 60 * 1000,
  });
  const activeIframeSpec = useMemo(() => {
    const specs = iframeSpecs.data;
    if (!specs) return undefined;
    // Match either the built-in iframe path OR any custom /i/<slug>
    return (
      specs.find((s) => s.path === pathname) ||
      customInsights.find((s) => s.path === pathname)
    );
  }, [iframeSpecs.data, customInsights, pathname]);

  // /admin/vault and /admin/keycloak are not in /api/iframes/specs but
  // still need overflow-hidden so their embeds fill the main pane.
  const isAdminEmbed =
    pathname === "/admin/vault" ||
    pathname === "/admin/keycloak" ||
    pathname === "/admin/stackgres" ||
    pathname === "/admin/workspaces";
  const iframeFillMain = Boolean(activeIframeSpec) || isAdminEmbed;

  // Cmd+K / Ctrl+K opens the search modal.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSearchOpen((v) => !v);
      } else if (e.key === "Escape" && searchOpen) {
        setSearchOpen(false);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [searchOpen]);

  return (
    <div className="flex h-full min-h-screen flex-col bg-background text-foreground">
      {/* Dev auth bypass banner. Shown only when the backend has
          DISABLE_AUTH_FOR_DEV=true. Visible across every route so the
          operator can never forget the SPA is unauthenticated. */}
      {authBypass && (
        <div
          role="status"
          data-testid="auth-bypass-banner"
          className="flex items-center justify-center gap-2 border-b border-amber-300 bg-amber-100 px-4 py-1.5 text-xs font-medium text-amber-900 dark:border-amber-700 dark:bg-amber-950 dark:text-amber-100"
        >
          <AlertTriangle className="h-3.5 w-3.5" />
          <span>
            SSO disabled — pre-production mode
            {appEnv ? ` (env: ${appEnv})` : ""}
          </span>
        </div>
      )}
      <div className="flex min-h-0 flex-1">
      {/* ───────────────────────────── Sidebar ───────────────────────────── */}
      <aside
        className={cn(
          "sticky top-0 flex h-screen shrink-0 flex-col border-r border-border bg-card transition-[width] duration-200",
          sidebarCollapsed ? "w-[68px]" : "w-[256px]",
        )}
      >
        {/* Brand */}
        <div
          className={cn(
            "flex h-14 items-center justify-center border-b border-border",
            sidebarCollapsed ? "px-0" : "px-4",
          )}
        >
          <Link to="/" className="flex items-center gap-2 overflow-hidden">
            <HorizontalLockup size={sidebarCollapsed ? 24 : 28} iconOnly={sidebarCollapsed} />
          </Link>
        </div>

        {/* Quick search trigger (Cmd+K). */}
        <div className="px-3 pt-3">
          <button
            type="button"
            onClick={() => setSearchOpen(true)}
            className={cn(
              "flex w-full items-center gap-2 rounded-md border border-border bg-muted/30 px-2.5 py-1.5 text-left text-xs text-muted-foreground transition-colors hover:bg-muted/60",
              sidebarCollapsed && "justify-center px-0",
            )}
            title={sidebarCollapsed ? "Search (⌘K)" : undefined}
            aria-label="Search pages"
          >
            <Search className="h-3.5 w-3.5 shrink-0" />
            {!sidebarCollapsed && (
              <>
                <span className="truncate">Search…</span>
                <kbd className="ml-auto rounded border border-border bg-background px-1.5 py-0.5 text-[10px] font-mono">
                  ⌘K
                </kbd>
              </>
            )}
          </button>
        </div>

        {/* Nav */}
        <nav className="flex-1 overflow-y-auto p-2">
          {(() => {
            // Merge built-in NAV with DB nav_sections so admin-created
            // sections appear, and custom sites land under their chosen
            // section (Platform / Insights / … / External / custom).
            const builtinByLabel = new Map(
              NAV.map((g) => [g.label.toLowerCase(), g]),
            );
            const orderedLabels: {
              label: string;
              icon?: LucideIcon;
              key: string;
            }[] = [];
            const seen = new Set<string>();
            const sectionRows =
              navSections.length > 0
                ? [...navSections].sort(
                    (a, b) =>
                      a.sort_order - b.sort_order ||
                      a.label.localeCompare(b.label),
                  )
                : NAV.map((g, i) => ({
                    key: g.label.toLowerCase(),
                    label: g.label,
                    sort_order: (i + 1) * 10,
                    link_mode:
                      g.label === "External" ? "external" : "iframe",
                    system: true,
                    icon: null,
                  }));
            for (const sec of sectionRows) {
              const label = sec.label;
              const lk = label.toLowerCase();
              if (seen.has(lk)) continue;
              seen.add(lk);
              const builtin = builtinByLabel.get(lk);
              orderedLabels.push({
                label,
                key: sec.key,
                icon: builtin?.icon ?? lucideIconFor(sec.icon),
              });
            }
            // Keep any built-in NAV group that somehow isn't in DB yet.
            for (const g of NAV) {
              const lk = g.label.toLowerCase();
              if (seen.has(lk)) continue;
              seen.add(lk);
              orderedLabels.push({
                label: g.label,
                key: lk,
                icon: g.icon,
              });
            }

            const customForSection = (secKey: string, secLabel: string) =>
              customInsights.filter((s) => {
                const sk = (s.section || "").toLowerCase();
                const gl = (s.group || "").toLowerCase();
                return (
                  sk === secKey.toLowerCase() ||
                  gl === secLabel.toLowerCase() ||
                  (!sk && gl === secLabel.toLowerCase())
                );
              });

            return orderedLabels.map(({ label, icon: GroupIcon, key }) => {
              const builtin = builtinByLabel.get(label.toLowerCase());
              const visibleItems = (builtin?.items ?? [])
                .filter(
                  (it) =>
                    (!it.adminOnly || user?.is_admin) &&
                    moduleAllowed(it.moduleKey, it.moduleOptIn) &&
                    groupsAllowed(it.requiredGroups) &&
                    // External links exist only for this environment's cloud and warehouse.
                    (!it.external || !iframeSpecs.data || iframeSpecs.data.some((s) => s.path === it.to)),
                )
                .map((it) => {
                  if (!it.external) return it;
                  const spec = iframeSpecs.data?.find((s) => s.path === it.to);
                  return {
                    ...it,
                    label: spec?.title || it.label,
                    hint: spec?.hint || it.hint,
                    // Real absolute URL — never the SPA path.
                    to: resolveExternalHref(it.to, iframeSpecs.data),
                  };
                });
              const customItems: NavItem[] = customForSection(key, label)
                .filter(
                  (s) =>
                    groupsAllowed(s.required_groups || []) &&
                    moduleAllowed(s.module_key ?? undefined),
                )
                .map((s) => ({
                  // External bookmarks use the absolute URL as href;
                  // iframe sites use /i/<slug>.
                  to: s.external ? s.base_url || s.path : s.path,
                  icon: lucideIconFor(s.icon),
                  label: s.title,
                  hint: s.hint ?? undefined,
                  external: Boolean(s.external),
                  moduleKey: s.module_key ?? undefined,
                  requiredGroups: s.required_groups || [],
                }));
              const items = [...visibleItems, ...customItems];
              if (items.length === 0) return null;
              return (
                <div key={key || label} className="mb-3">
                  {!sidebarCollapsed && (
                    <div className="flex items-center gap-1.5 px-3 py-1.5 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/70">
                      {GroupIcon && <GroupIcon className="h-3 w-3" />}
                      <span>{label}</span>
                    </div>
                  )}
                  <ul className="space-y-0.5">
                    {items.map((item) => (
                      <SidebarItem
                        key={`${item.to}:${item.label}`}
                        item={item}
                        collapsed={sidebarCollapsed}
                      />
                    ))}
                  </ul>
                </div>
              );
            });
          })()}
        </nav>

        {/* Collapse toggle */}
        <button
          onClick={toggleSidebar}
          aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          className="m-2 flex h-8 items-center justify-center gap-2 rounded-md border border-border text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
        >
          {sidebarCollapsed ? (
            <ChevronRight className="h-3.5 w-3.5" />
          ) : (
            <>
              <ChevronLeft className="h-3.5 w-3.5" />
              <span>Collapse</span>
            </>
          )}
        </button>
      </aside>

      {/* ─────────────────────────── Main area ─────────────────────────── */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Top bar */}
        <header className="sticky top-0 z-20 flex h-14 items-center gap-3 border-b border-border bg-background/80 px-6 backdrop-blur">
          <div className="flex items-center gap-1.5 text-sm">
            <span className="text-muted-foreground">fast2.dev</span>
            <ChevronRight className="h-3.5 w-3.5 text-muted-foreground/60" />
            <span className="font-medium">{breadcrumb}</span>
          </div>

          <button
            type="button"
            onClick={() => setSearchOpen(true)}
            className="ml-6 hidden h-8 min-w-[280px] max-w-md flex-1 items-center gap-2 rounded-md border border-border bg-muted/30 px-3 text-left text-sm text-muted-foreground transition-colors hover:bg-muted/60 md:flex"
          >
            <Search className="h-3.5 w-3.5" />
            <span>Search projects, models, alerts…</span>
            <kbd className="ml-auto rounded border border-border bg-background px-1.5 py-0.5 text-[10px] font-mono text-muted-foreground">
              ⌘K
            </kbd>
          </button>

          {/* Inline iframe pill, sits inside the topbar (not over
              the iframe). Mounted only when the active route matches an
              iframe spec from /api/iframes/specs or a custom Insights
              spec from /api/insights/specs. Replaces the previous pill
              that floated at top=97 and overlapped embedded apps' own
              top-right chrome (Airbyte's Connections / Sources /
              Destinations / Builder / Workspace settings, etc.). */}
          {activeIframeSpec && (
            <IframePill
              spec={{
                ...activeIframeSpec,
                hint: activeIframeSpec.hint ?? undefined,
              }}
            />
          )}

          <div className="ml-auto flex items-center gap-3">
            {/* "What's new" (v0.1) and Notifications buttons removed.
                Both were inert (no data behind them); they are reintroduced
                once enable_whats_new / enable_notifications feature flags
                land. */}
            <VersionBadge isAdmin={Boolean(user?.is_admin)} />
            <AvatarMenu />
          </div>
        </header>

        <main
          className={cn(
            "h-full min-h-0 flex-1",
            // Iframe routes (Vault, Airflow, Airbyte, admin Keycloak
            // embed, etc.) need `overflow-hidden` so the iframe fills
            // the viewport without a scrollbar fighting the
            // replaced-element intrinsic minimum size. Normal routes
            // need `overflow-y-auto` so long pages like /admin/modules
            // can scroll inside the shell instead of pushing the layout
            // taller than the viewport.
            iframeFillMain ? "overflow-hidden" : "overflow-y-auto",
          )}
        >
          <Outlet />
        </main>
      </div>
      </div>

      {/* Cmd+K search modal — includes live custom iframe sites from
          the same /api/insights/specs query the sidebar uses. */}
      {searchOpen && (
        <SearchModal
          onClose={() => setSearchOpen(false)}
          customInsights={customInsights.filter((s) =>
            groupsAllowed(s.required_groups || []),
          )}
          iframeSpecs={iframeSpecs.data}
        />
      )}

      {/* In-house toast viewport. Rendered once at the shell
          level so any route can call toast.success/error/info(). */}
      <ToastViewport />
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* Sidebar item — single nav entries and expandable groups with children.    */
/* External items render as <a target="_blank"> so we don't navigate the SPA.*/
/* -------------------------------------------------------------------------- */

function SidebarItem({
  item,
  collapsed,
}: {
  item: NavItem;
  collapsed: boolean;
}) {
  const { pathname } = useLocation();
  const hasChildren = !!item.children?.length;
  const isOnItem = pathname === item.to;
  const isOnChild =
    hasChildren && item.children!.some((c) => pathname === c.to);
  const open = isOnItem || isOnChild;
  const [manualOpen, setManualOpen] = useState(false);
  const expanded = hasChildren ? manualOpen || open : false;

  const baseCls = cn(
    "group relative flex items-center gap-3 rounded-md px-3 py-1.5 text-sm transition-colors",
    isOnItem
      ? "bg-primary/10 text-foreground"
      : "text-muted-foreground hover:bg-muted hover:text-foreground",
  );

  if (item.external) {
    // Pure hyperlink — never a React Router NavLink. ``item.to`` must be
    // an absolute http(s) URL (resolved by the sidebar from iframe specs).
    const href = item.to;
    const hint = item.label === "Data Repository" ? gitProviderLabel(href) ?? item.hint : item.hint;
    return (
      <li>
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          className={baseCls}
          title={collapsed ? item.label : hint || item.label}
        >
          <item.icon className="h-4 w-4 shrink-0" />
          {!collapsed && (
            <div className="flex min-w-0 flex-1 flex-col">
              <span className="flex items-center gap-1.5 truncate leading-tight">
                {item.label}
                <ExternalLink className="h-3 w-3 shrink-0 opacity-60" />
              </span>
              {hint && (
                <span className="truncate text-[10px] text-muted-foreground/70">
                  {hint}
                </span>
              )}
            </div>
          )}
        </a>
      </li>
    );
  }

  if (!hasChildren) {
    return (
      <li>
        <NavLink
          to={item.to}
          end={item.to === "/"}
          className={baseCls}
          title={collapsed ? item.label : undefined}
        >
          {isOnItem && (
            <span
              aria-hidden
              className="absolute inset-y-1 left-0 w-0.5 rounded-r-full bg-primary"
            />
          )}
          <item.icon className="h-4 w-4 shrink-0" />
          {!collapsed && (
            <div className="flex min-w-0 flex-1 flex-col">
              <span className="truncate leading-tight">{item.label}</span>
              {item.hint && (
                <span className="truncate text-[10px] text-muted-foreground/70">
                  {item.hint}
                </span>
              )}
            </div>
          )}
        </NavLink>
      </li>
    );
  }

  return (
    <li>
      <button
        type="button"
        onClick={() => setManualOpen((v) => !v)}
        className={baseCls}
        title={collapsed ? item.label : undefined}
      >
        {isOnItem && (
          <span
            aria-hidden
            className="absolute inset-y-1 left-0 w-0.5 rounded-r-full bg-primary"
          />
        )}
        <item.icon className="h-4 w-4 shrink-0" />
        {!collapsed && (
          <>
            <span className="truncate">{item.label}</span>
            <ChevronRight
              className={cn(
                "ml-auto h-3.5 w-3.5 shrink-0 transition-transform",
                expanded && "rotate-90",
              )}
            />
          </>
        )}
      </button>
      {!collapsed && expanded && (
        <ul className="ml-7 mt-0.5 space-y-0.5 border-l border-border pl-2">
          {item.children!.map((c) => {
            const active = pathname === c.to;
            return (
              <li key={c.to}>
                <NavLink
                  to={c.to}
                  end
                  className={cn(
                    "block rounded-md px-2 py-1 text-xs transition-colors",
                    active
                      ? "bg-primary/10 font-medium text-foreground"
                      : "text-muted-foreground hover:bg-muted hover:text-foreground",
                  )}
                >
                  {c.label}
                </NavLink>
              </li>
            );
          })}
        </ul>
      )}
    </li>
  );
}

/* -------------------------------------------------------------------------- */
/* Cmd+K search modal — fuzzy filter over flattened sidebar entries plus     */
/* live custom sites from /api/insights/specs (any section). Disabled sites  */
/* are omitted.                                                              */
/* -------------------------------------------------------------------------- */

function SearchModal({
  onClose,
  customInsights,
  iframeSpecs,
}: {
  onClose: () => void;
  customInsights: InsightsSpec[];
  iframeSpecs?: IframePillSpec[];
}) {
  const [q, setQ] = useState("");
  const navigate = useNavigate();
  const { user } = useAuth();
  const all = useMemo(() => {
    const staticEntries = flattenNav()
      .filter((it) => {
        const src = NAV.flatMap((g) => g.items).find((i) => i.to === it.to);
        return !src?.adminOnly || user?.is_admin;
      })
      .map((it) =>
        it.external
          ? { ...it, to: resolveExternalHref(it.to, iframeSpecs) }
          : it,
      );
    const customEntries = customInsightsToSearchEntries(customInsights);
    const seen = new Set(staticEntries.map((e) => e.to));
    return [
      ...staticEntries,
      ...customEntries.filter((e) => !seen.has(e.to)),
    ];
  }, [user?.is_admin, customInsights, iframeSpecs]);
  const filtered = useMemo(() => {
    const t = q.trim().toLowerCase();
    if (!t) return all;
    return all.filter((e) =>
      [e.label, e.hint ?? "", e.group].some((s) => s.toLowerCase().includes(t)),
    );
  }, [q, all]);

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Search fast2.dev"
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/40 p-4 pt-[10vh] backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        className="w-full max-w-lg overflow-hidden rounded-lg border border-border bg-popover shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-2 border-b border-border px-3">
          <Search className="h-4 w-4 text-muted-foreground" />
          <input
            autoFocus
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search pages, projects, alerts…"
            className="h-10 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground"
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                const first = filtered[0];
                if (first) {
                  if (first.external) {
                    window.open(first.to, "_blank", "noopener,noreferrer");
                  } else {
                    navigate(first.to);
                  }
                  onClose();
                }
              }
            }}
          />
          <kbd className="rounded border border-border bg-background px-1.5 py-0.5 text-[10px] font-mono text-muted-foreground">
            ESC
          </kbd>
        </div>
        <ul className="max-h-[60vh] overflow-y-auto p-1">
          {filtered.length === 0 && (
            <li className="px-3 py-6 text-center text-sm text-muted-foreground">
              No matches.
            </li>
          )}
          {filtered.slice(0, 25).map((e) => {
            const ItemIcon = e.icon;
            const content = (
              <>
                <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-border bg-card">
                  <ItemIcon className="h-3.5 w-3.5" />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm">{e.label}</span>
                  {e.hint && (
                    <span className="block truncate text-[10px] text-muted-foreground">
                      {e.hint}
                    </span>
                  )}
                </span>
                <span className="text-[10px] uppercase tracking-wider text-muted-foreground/70">
                  {e.group}
                </span>
                {e.external && <ExternalLink className="h-3 w-3 text-muted-foreground/60" />}
              </>
            );
            return (
              <li key={e.to}>
                {e.external ? (
                  <a
                    href={e.to}
                    target="_blank"
                    rel="noopener noreferrer"
                    onClick={onClose}
                    className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-muted"
                  >
                    {content}
                  </a>
                ) : (
                  <button
                    type="button"
                    onClick={() => {
                      navigate(e.to);
                      onClose();
                    }}
                    className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-muted"
                  >
                    {content}
                  </button>
                )}
              </li>
            );
          })}
        </ul>
        <div className="flex items-center justify-between border-t border-border bg-muted/20 px-3 py-1.5 text-[10px] text-muted-foreground">
          <span>↵ open · ⌘K toggle</span>
          <span>fast2.dev</span>
        </div>
      </div>
    </div>
  );
}
