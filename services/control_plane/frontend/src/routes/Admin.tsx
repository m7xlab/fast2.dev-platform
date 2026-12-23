import { useEffect, useMemo, useState } from "react";
import {
  Link,
  NavLink,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "@/stores/auth";
import { api } from "@/lib/api";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/Card";
import { Button } from "@/components/Button";
import {
  AlertTriangle,
  Boxes,
  Database,
  KeyRound,
  Laptop,
  LayoutDashboard,
  LineChart,
  Loader2,
  Lock,
  Palette,
  Pencil,
  Plus,
  RotateCcw,
  ShieldCheck,
  Tag,
  Trash2,
  Wrench,
  ExternalLink,
  GitPullRequest,
  type LucideIcon,
} from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/Dialog";
import { cn } from "@/lib/utils";
import { toast } from "@/components/Toast";
import { AdminAppearance } from "@/routes/admin/Appearance";
import { AdminPrDescriptions } from "@/routes/admin/PrDescriptions";
import { AdminPlatformVersion } from "@/routes/admin/PlatformVersion";
import { LoadingFrame } from "@/components/LoadingFrame";
import { ThemeBridgeFrame, useThemeBridge } from "@/routes/IframePage";

/**
 * Administrator Panel.
 *
 * Sub-routes (mounted under /admin/* from App.tsx):
 *   /admin              → Overview + launcher cards
 *   /admin/vault        → embedded Vault iframe (admin-only)
 *   /admin/keycloak     → embedded Keycloak admin console iframe
 *   /admin/modules      → DB-backed module enable/disable
 *   /admin/iframe-sites → Custom iframe site CRUD
 *   /admin/appearance   → Custom company logos (`branding_logos`)
 *
 * The persistent module registry / custom-iframe configurator is backed
 * by the SQLAlchemy tables (`modules`, `module_overrides`,
 * `iframe_sites`) — see `alembic/versions/0006_modules_and_iframe_sites.py`.
 */

interface IframeInfo {
  base_url: string;
  expires_at?: string;
  label?: string;
  hint?: string;
  configured?: boolean;
  theme_sync?: string | null;
}

interface ModuleRow {
  key: string;
  label: string;
  section: string;
  icon: string | null;
  sort_order: number;
  default_enabled: boolean;
  enabled: boolean;
  has_override: boolean;
  description: string | null;
  path: string | null;
  kind: string;
  overrides?: { role_or_group: string; enabled: boolean }[];
}

interface IframeSiteRow {
  id: number;
  slug: string;
  name: string;
  url: string;
  icon: string | null;
  hint: string | null;
  section: string;
  enabled: boolean;
  required_groups: string[];
  created_at: string | null;
  updated_at: string | null;
}

interface NavSectionRow {
  key: string;
  label: string;
  sort_order: number;
  link_mode: string;
  system: boolean;
  icon: string | null;
}

/** Live Keycloak groups for the iframe-site RBAC multi-select.
 * Falls back to a short static list if the admin API is unavailable. */
function useKeycloakGroups() {
  return useQuery({
    queryKey: ["admin-keycloak-groups"],
    queryFn: () =>
      api.get<{ items: string[]; source: string }>(
        "/api/admin/keycloak/groups",
      ),
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
}

function useNavSections() {
  return useQuery({
    queryKey: ["nav-sections"],
    queryFn: () =>
      api.get<{ items: NavSectionRow[] }>("/api/nav-sections"),
    staleTime: 60 * 1000,
  });
}

interface AdminTab {
  to: string;
  label: string;
  icon: LucideIcon;
  end?: boolean;
}

const ADMIN_TABS: AdminTab[] = [
  { to: "/admin", label: "Overview", icon: ShieldCheck, end: true },
  { to: "/admin/platform-version", label: "Platform version", icon: Tag },
  { to: "/admin/modules", label: "Modules", icon: Boxes },
  { to: "/admin/iframe-sites", label: "Iframe & External Sites", icon: LineChart },
  { to: "/admin/appearance", label: "Appearance", icon: Palette },
  { to: "/admin/pr-descriptions", label: "PR descriptions", icon: GitPullRequest },
  { to: "/admin/keycloak", label: "Keycloak", icon: KeyRound },
  { to: "/admin/vault", label: "Vault", icon: Wrench },
  { to: "/admin/stackgres", label: "StackGres", icon: Database },
  { to: "/admin/workspaces", label: "Workspaces", icon: Laptop },
];

/** Allow-list of Lucide icon names exposed in the iframe-site form.
 * The SPA maps these strings to components via a dynamic lookup so we
 * never import an arbitrary string as a component (which would crash
 * the Vite build). */
const ALLOWED_ICONS: string[] = [
  "Activity",
  "Airplay",
  "AlertTriangle",
  "Anchor",
  "Aperture",
  "Archive",
  "BarChart",
  "BarChart2",
  "BarChart3",
  "Bell",
  "BookOpen",
  "Box",
  "Boxes",
  "Briefcase",
  "Calendar",
  "Camera",
  "Cast",
  "ChartPie",
  "Check",
  "ChevronRight",
  "Circle",
  "Clipboard",
  "Clock",
  "Cloud",
  "Cog",
  "Compass",
  "Container",
  "Copy",
  "Cpu",
  "Database",
  "Disc",
  "DollarSign",
  "Edit",
  "ExternalLink",
  "Eye",
  "FastForward",
  "File",
  "FileText",
  "Film",
  "Filter",
  "Flag",
  "Folder",
  "GitBranch",
  "GitMerge",
  "Github",
  "Gitlab",
  "Globe",
  "Grid",
  "HardDrive",
  "Hash",
  "Headphones",
  "Heart",
  "Home",
  "Image",
  "Inbox",
  "Info",
  "Key",
  "KeyRound",
  "Layers",
  "LayoutDashboard",
  "LifeBuoy",
  "Lightbulb",
  "Link",
  "List",
  "Loader",
  "Lock",
  "Mail",
  "Map",
  "MapPin",
  "Menu",
  "MessageCircle",
  "MessageSquare",
  "Mic",
  "Monitor",
  "Moon",
  "MousePointer",
  "Music",
  "Navigation",
  "Package",
  "Paperclip",
  "Pause",
  "Pen",
  "Phone",
  "PieChart",
  "Play",
  "Plug",
  "Plus",
  "Printer",
  "RefreshCw",
  "Rocket",
  "Save",
  "Search",
  "Send",
  "Settings",
  "Share",
  "Shield",
  "ShieldAlert",
  "ShieldCheck",
  "ShoppingBag",
  "ShoppingCart",
  "Shuffle",
  "Sidebar",
  "SkipBack",
  "SkipForward",
  "Slack",
  "Sliders",
  "Smartphone",
  "Speaker",
  "Sparkles",
  "Star",
  "StopCircle",
  "Sun",
  "Sunrise",
  "Sunset",
  "Target",
  "Terminal",
  "ThumbsUp",
  "ToggleLeft",
  "ToggleRight",
  "Tool",
  "Trash",
  "Trash2",
  "Trello",
  "TrendingUp",
  "Truck",
  "Tv",
  "Twitch",
  "Twitter",
  "Type",
  "Umbrella",
  "Underline",
  "Unlock",
  "Upload",
  "User",
  "UserCheck",
  "Users",
  "Video",
  "Voicemail",
  "Volume",
  "Wifi",
  "Wind",
  "Workflow",
  "Wrench",
  "Zap",
  "ZapOff",
  "ZoomIn",
  "ZoomOut",
];

/* ------------------------------------------------------------------ */
/* Top-level Admin component — renders a tabbed chrome around <Routes> */
/* ------------------------------------------------------------------ */

export function Admin() {
  const { user } = useAuth();
  const location = useLocation();
  // Vault / Keycloak tabs mount a full-bleed iframe. They need a height
  // chain (h-full → flex-1 → absolute iframe) or the embed collapses to
  // 0px — blank page, no console errors. Other admin tabs stay scrollable.
  const isEmbed =
    location.pathname === "/admin/vault" ||
    location.pathname === "/admin/keycloak" ||
    location.pathname === "/admin/stackgres" ||
    location.pathname === "/admin/workspaces";

  if (!user?.is_admin) {
    return (
      <div className="mx-auto max-w-2xl space-y-4 p-8 text-center">
        <h1 className="text-xl font-semibold">Administrator panel</h1>
        <p className="text-sm text-muted-foreground">
          This page requires administrator access. Sign in with an account
          that has the <code>Admin</code> realm role or belongs to the
          <code>Administrators</code> group in Keycloak.
        </p>
      </div>
    );
  }

  return (
    <div
      className={cn(
        "flex min-h-0 flex-col p-6",
        isEmbed ? "h-full gap-4" : "space-y-4",
      )}
    >
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">
            Administrator panel
          </h1>
          <p className="text-sm text-muted-foreground">
            Platform modules, home charts, custom iframe mounts, and embedded admin tools.
          </p>
        </div>
        <nav
          aria-label="Admin sections"
          className="flex flex-wrap gap-1 rounded-md border border-border bg-card p-1"
        >
          {ADMIN_TABS.map((t) => {
            const Icon = t.icon;
            return (
              <NavLink
                key={t.to}
                to={t.to}
                end={t.end}
                className={({ isActive }) =>
                  cn(
                    "flex items-center gap-1.5 rounded-sm px-2.5 py-1 text-sm transition-colors",
                    isActive
                      ? "bg-primary text-primary-foreground"
                      : "text-muted-foreground hover:bg-muted hover:text-foreground",
                  )
                }
              >
                <Icon className="h-3.5 w-3.5" />
                {t.label}
              </NavLink>
            );
          })}
        </nav>
      </header>
      <div className={cn(isEmbed && "flex min-h-0 flex-1 flex-col")}>
        <Routes location={location}>
          <Route index element={<AdminOverview />} />
          <Route path="platform-version" element={<AdminPlatformVersion />} />
          <Route path="modules" element={<AdminModules />} />
          <Route path="iframe-sites" element={<AdminIframeSites />} />
          <Route path="appearance" element={<AdminAppearance />} />
          <Route path="pr-descriptions" element={<AdminPrDescriptions />} />
          <Route path="vault" element={<AdminIframe tool="vault" />} />
          <Route path="keycloak" element={<AdminIframe tool="keycloak" />} />
          <Route path="stackgres" element={<AdminIframe tool="stackgres" />} />
          <Route path="workspaces" element={<AdminIframe tool="workspaces" />} />
        </Routes>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* /admin — Overview tab                                                */
/* ------------------------------------------------------------------ */

const ADMIN_TOOLS: { title: string; desc: string; to: string; icon: LucideIcon }[] = [
  { title: "Platform version", desc: "Installed release and available upgrades.", to: "/admin/platform-version", icon: Tag },
  { title: "Keycloak", desc: "Identity and realm administration.", to: "/admin/keycloak", icon: KeyRound },
  { title: "Vault", desc: "Secrets and credentials.", to: "/admin/vault", icon: Wrench },
  { title: "StackGres", desc: "PostgreSQL clusters and operations.", to: "/admin/stackgres", icon: Database },
  { title: "Workspaces", desc: "IDE users and their servers.", to: "/admin/workspaces", icon: Laptop },
  { title: "Modules", desc: "Enable or disable sidebar modules.", to: "/admin/modules", icon: Boxes },
  { title: "Iframe & External Sites", desc: "Embedded sites and External links.", to: "/admin/iframe-sites", icon: LineChart },
  { title: "Appearance", desc: "Replace the logo with your own.", to: "/admin/appearance", icon: Palette },
  { title: "PR descriptions", desc: "How console pull requests are described.", to: "/admin/pr-descriptions", icon: GitPullRequest },
];

function AdminOverview() {
  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <Card>
        <CardHeader>
          <CardTitle>Embedded admin tools</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-wrap gap-3">
          {ADMIN_TOOLS.map((tool) => (
            <AdminToolCard
              key={tool.to}
              {...tool}
              className="min-w-0 flex-1 basis-full sm:basis-[calc(50%-0.375rem)] lg:basis-[calc(25%-0.5625rem)]"
            />
          ))}
        </CardContent>
      </Card>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* /admin/modules — DB-backed module toggles                          */
/* ------------------------------------------------------------------ */

function AdminModules() {
  const queryClient = useQueryClient();
  const list = useQuery({
    queryKey: ["admin-modules-all"],
    queryFn: () => api.get<{ items: ModuleRow[] }>("/api/modules/all"),
  });

  const patch = useMutation({
    mutationFn: (args: { key: string; default_enabled: boolean }) =>
      api.patch(`/api/modules/${encodeURIComponent(args.key)}`, {
        default_enabled: args.default_enabled,
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["admin-modules-all"] });
      queryClient.invalidateQueries({ queryKey: ["modules-effective"] });
      toast.success("Module updated");
    },
    onError: (err: Error) => toast.error(`Update failed: ${err.message}`),
  });

  const resetOverride = useMutation({
    mutationFn: (key: string) =>
      api.del(`/api/modules/${encodeURIComponent(key)}/override`),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["admin-modules-all"] });
      queryClient.invalidateQueries({ queryKey: ["modules-effective"] });
      toast.success("Overrides cleared");
    },
    onError: (err: Error) => toast.error(`Reset failed: ${err.message}`),
  });

  const grouped = useMemo(() => {
    const groups: Record<string, ModuleRow[]> = {};
    for (const m of list.data?.items ?? []) {
      const sec = m.section ?? "Other";
      groups[sec] = groups[sec] || [];
      groups[sec]!.push(m);
    }
    for (const k of Object.keys(groups)) {
      groups[k]!.sort((a, b) => a.sort_order - b.sort_order);
    }
    return groups;
  }, [list.data]);

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <header className="flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold tracking-tight">Modules</h2>
          <p className="text-sm text-muted-foreground">
            Toggle which platform features show up in the sidebar.
            Disabled modules are hidden from the left nav for everyone
            (including admins). Changes persist in Postgres (survive
            pod restarts).
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => list.refetch()}
          disabled={list.isFetching}
        >
          {list.isFetching ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            "Refresh"
          )}
        </Button>
      </header>

      {list.isLoading && (
        <div className="flex justify-center p-8 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
        </div>
      )}

      {list.error && (
        <Card>
          <CardContent className="space-y-2 p-6 text-sm">
            <p className="font-medium text-destructive">Load failed</p>
            <pre className="overflow-auto rounded bg-muted p-3 text-xs">
              {String((list.error as Error).message ?? list.error)}
            </pre>
          </CardContent>
        </Card>
      )}

      {grouped &&
        Object.entries(grouped).map(([section, rows]) => (
          <Card key={section}>
            <CardHeader>
              <CardTitle>{section}</CardTitle>
            </CardHeader>
            <CardContent>
              <div className="space-y-2">
                {rows.map((m) => (
                  <div
                    key={m.key}
                    className="flex items-center justify-between rounded-md border border-border px-3 py-2"
                  >
                    <div>
                      <div className="text-sm">{m.label}</div>
                      <div className="font-mono text-xs text-muted-foreground">
                        {m.key}
                        {m.path ? `  → ${m.path}` : ""}
                        {m.overrides && m.overrides.length > 0 ? (
                          <span className="ml-2 rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-900 dark:bg-amber-950 dark:text-amber-200">
                            {m.overrides.length} override
                            {m.overrides.length === 1 ? "" : "s"}
                          </span>
                        ) : null}
                      </div>
                    </div>
                    <div className="flex items-center gap-3">
                      {m.overrides && m.overrides.length > 0 && (
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => resetOverride.mutate(m.key)}
                          disabled={resetOverride.isPending}
                        >
                          Reset
                        </Button>
                      )}
                      <label className="inline-flex cursor-pointer items-center">
                        <input
                          type="checkbox"
                          className="peer sr-only"
                          checked={m.default_enabled}
                          onChange={(e) =>
                            patch.mutate({
                              key: m.key,
                              default_enabled: e.target.checked,
                            })
                          }
                        />
                        <span
                          aria-hidden
                          className={cn(
                            "relative inline-block h-5 w-9 rounded-full transition-colors",
                            m.default_enabled
                              ? "bg-primary"
                              : "bg-muted-foreground/30",
                          )}
                        >
                          <span
                            className={cn(
                              "absolute top-0.5 left-0.5 h-4 w-4 rounded-full bg-white transition-transform",
                              m.default_enabled
                                ? "translate-x-4"
                                : "translate-x-0",
                            )}
                          />
                        </span>
                      </label>
                    </div>
                  </div>
                ))}
              </div>
            </CardContent>
          </Card>
        ))}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* /admin/iframe-sites — Custom iframe configurator                    */
/* ------------------------------------------------------------------ */

type SitesKind = "iframe" | "external";

interface ExternalLinkRow {
  key: string;
  path: string;
  title: string;
  hint: string | null;
  default_url: string;
  override_url: string | null;
  effective_url: string;
  overridable: boolean;
}

function useExternalSectionKeys(): Set<string> {
  const sections = useNavSections();
  return useMemo(() => {
    const keys = new Set(
      (sections.data?.items ?? [])
        .filter((s) => s.link_mode === "external")
        .map((s) => s.key),
    );
    if (keys.size === 0) keys.add("external");
    return keys;
  }, [sections.data]);
}

function AdminIframeSites() {
  const [view, setView] = useState<SitesKind>("iframe");
  const views: [SitesKind, string][] = [
    ["iframe", "Iframe sites"],
    ["external", "External links"],
  ];

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <header>
        <h2 className="text-lg font-semibold tracking-tight">
          Iframe &amp; External Sites
        </h2>
        <p className="text-sm text-muted-foreground">
          Iframe sites open inside the console. External links open in a new
          tab from the External menu.
        </p>
      </header>

      <div
        role="tablist"
        className="inline-flex rounded-md border border-border p-0.5 text-sm"
      >
        {views.map(([v, label]) => (
          <button
            key={v}
            type="button"
            role="tab"
            aria-selected={view === v}
            onClick={() => setView(v)}
            className={cn(
              "rounded px-3 py-1",
              view === v
                ? "bg-muted font-medium text-foreground"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            {label}
          </button>
        ))}
      </div>

      {view === "iframe" ? (
        <CustomSitesPanel kind="iframe" />
      ) : (
        <>
          <BuiltinExternalLinks />
          <CustomSitesPanel kind="external" />
        </>
      )}
    </div>
  );
}

function BuiltinExternalLinks() {
  const list = useQuery({
    queryKey: ["admin-external-links"],
    queryFn: () => api.get<{ items: ExternalLinkRow[] }>("/api/external-links"),
  });

  return (
    <section className="space-y-2">
      <div>
        <h3 className="text-sm font-semibold">Platform links</h3>
        <p className="text-xs text-muted-foreground">
          Generated from the deployment. The Google links can be overridden;
          the data repository is fixed by the deployment.
        </p>
      </div>
      {list.isLoading && (
        <div className="flex justify-center p-6 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
        </div>
      )}
      {list.data?.items.map((link) => (
        <BuiltinExternalLinkCard key={link.key} link={link} />
      ))}
    </section>
  );
}

function BuiltinExternalLinkCard({ link }: { link: ExternalLinkRow }) {
  const queryClient = useQueryClient();
  const [url, setUrl] = useState(link.effective_url);
  useEffect(() => setUrl(link.effective_url), [link.effective_url]);

  const save = useMutation({
    mutationFn: (value: string | null) =>
      api.put<ExternalLinkRow>(`/api/external-links/${link.key}`, { url: value }),
    onSuccess: (_data, value) => {
      queryClient.invalidateQueries({ queryKey: ["admin-external-links"] });
      queryClient.invalidateQueries({ queryKey: ["iframe-specs"] });
      queryClient.invalidateQueries({ queryKey: ["insights-specs"] });
      toast.success(value ? `${link.title} link updated` : `${link.title} reset to deployment value`);
    },
    onError: (err: Error) => toast.error(`Save failed: ${err.message}`),
  });

  const dirty = url.trim() !== link.effective_url;

  return (
    <Card>
      <CardContent className="space-y-2 p-4 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{link.title}</span>
          {!link.overridable && (
            <span className="inline-flex items-center gap-1 rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
              <Lock className="h-3 w-3" />
              Set by deployment
            </span>
          )}
          {link.override_url && (
            <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-900 dark:bg-amber-950 dark:text-amber-200">
              Overridden
            </span>
          )}
        </div>
        {link.overridable ? (
          <div className="flex items-center gap-2">
            <input
              type="url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              className="block w-full rounded-md border border-border bg-background px-2 py-1.5 font-mono text-xs"
            />
            <Button
              size="sm"
              disabled={!dirty || !url.trim() || save.isPending}
              onClick={() => save.mutate(url.trim())}
            >
              {save.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : "Save"}
            </Button>
            {link.override_url && (
              <Button
                size="sm"
                variant="outline"
                title="Reset to deployment value"
                disabled={save.isPending}
                onClick={() => save.mutate(null)}
              >
                <RotateCcw className="h-3.5 w-3.5" />
              </Button>
            )}
          </div>
        ) : (
          <div className="break-all font-mono text-xs text-muted-foreground">
            {link.effective_url || "Not configured in the deployment"}
          </div>
        )}
        {link.override_url && (
          <p className="text-[11px] text-muted-foreground">
            Deployment value:{" "}
            <span className="break-all font-mono">{link.default_url}</span>
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function CustomSitesPanel({ kind }: { kind: SitesKind }) {
  const queryClient = useQueryClient();
  const externalKeys = useExternalSectionKeys();
  const list = useQuery({
    queryKey: ["admin-iframe-sites"],
    queryFn: () => api.get<{ items: IframeSiteRow[] }>("/api/iframe-sites"),
  });
  const items = (list.data?.items ?? []).filter(
    (s) => externalKeys.has(s.section) === (kind === "external"),
  );
  const isExternal = kind === "external";

  const [showForm, setShowForm] = useState(false);

  const remove = useMutation({
    mutationFn: (id: number) => api.del(`/api/iframe-sites/${id}`),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["admin-iframe-sites"] });
      queryClient.invalidateQueries({ queryKey: ["iframe-specs"] });
      queryClient.invalidateQueries({ queryKey: ["insights-specs"] });
      queryClient.invalidateQueries({ queryKey: ["nav-sections"] });
      toast.success("Site deleted");
    },
    onError: (err: Error) => toast.error(`Delete failed: ${err.message}`),
  });

  const toggleEnabled = useMutation({
    mutationFn: (s: IframeSiteRow) =>
      api.patch(`/api/iframe-sites/${s.id}`, { enabled: !s.enabled }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["admin-iframe-sites"] });
      queryClient.invalidateQueries({ queryKey: ["iframe-specs"] });
      queryClient.invalidateQueries({ queryKey: ["insights-specs"] });
    },
    onError: (err: Error) => toast.error(`Toggle failed: ${err.message}`),
  });

  return (
    <section className="space-y-3">
      <header className="flex items-center justify-between">
        <div>
          <h3 className="text-sm font-semibold">
            {isExternal ? "Custom external links" : "Custom iframe sites"}
          </h3>
          <p className="text-xs text-muted-foreground">
            {isExternal
              ? "Added links appear in the External menu and open in a new tab."
              : "New sites appear in the chosen sidebar section immediately after save."}
          </p>
        </div>
        <Button onClick={() => setShowForm((v) => !v)} size="sm">
          <Plus className="h-3.5 w-3.5" />
          {showForm ? "Close form" : isExternal ? "Add link" : "Add site"}
        </Button>
      </header>

      {showForm && (
        <IframeSiteForm
          kind={kind}
          onSaved={() => {
            setShowForm(false);
            queryClient.invalidateQueries({ queryKey: ["admin-iframe-sites"] });
            queryClient.invalidateQueries({ queryKey: ["iframe-specs"] });
            queryClient.invalidateQueries({ queryKey: ["insights-specs"] });
          }}
          onCancel={() => setShowForm(false)}
        />
      )}

      {list.isLoading && (
        <div className="flex justify-center p-8 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />
        </div>
      )}

      {list.data && items.length === 0 && (
        <Card>
          <CardContent className="p-6 text-sm text-muted-foreground">
            {isExternal ? (
              <>No custom external links yet. Click <b>Add link</b> to add one.</>
            ) : (
              <>No custom iframe sites registered yet. Click <b>Add site</b> to wire up your first one.</>
            )}
          </CardContent>
        </Card>
      )}

      {items.map((s) => (
        <Card key={s.id}>
          <CardContent className="space-y-2 p-4 text-sm">
            <div className="flex items-center justify-between gap-3">
              <div className="flex min-w-0 items-center gap-2">
                <span className="truncate font-medium">{s.name}</span>
                {!isExternal && (
                  <span className="font-mono text-xs text-muted-foreground">
                    /i/{s.slug}
                  </span>
                )}
                <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                  {s.icon ?? "LineChart"}
                </span>
                {s.required_groups && s.required_groups.length > 0 && (
                  <span
                    className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-900 dark:bg-amber-950 dark:text-amber-200"
                    title={s.required_groups.join(", ")}
                  >
                    {s.required_groups.length} group
                    {s.required_groups.length === 1 ? "" : "s"}
                  </span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => toggleEnabled.mutate(s)}
                >
                  {s.enabled ? "Enabled" : "Disabled"}
                </Button>
                <IframeSiteEditDialog site={s} />
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    if (
                      confirm(
                        isExternal
                          ? `Delete ${s.name}?`
                          : `Delete ${s.name}? The iframe route will 404.`,
                      )
                    ) {
                      remove.mutate(s.id);
                    }
                  }}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </Button>
              </div>
            </div>
            <div className="break-all font-mono text-xs text-muted-foreground">
              {s.url}
            </div>
            {s.hint && (
              <p className="text-xs text-muted-foreground">{s.hint}</p>
            )}
            {s.required_groups && s.required_groups.length > 0 && (
              <div className="flex flex-wrap gap-1">
                {s.required_groups.map((g) => (
                  <span
                    key={g}
                    className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground"
                  >
                    {g}
                  </span>
                ))}
              </div>
            )}
          </CardContent>
        </Card>
      ))}
    </section>
  );
}

function IframeSiteForm({
  kind = "iframe",
  onSaved,
  onCancel,
}: {
  kind?: SitesKind;
  onSaved: () => void;
  onCancel: () => void;
}) {
  const queryClient = useQueryClient();
  const groupsQuery = useKeycloakGroups();
  const sectionsQuery = useNavSections();
  const groupOptions = groupsQuery.data?.items ?? [];
  const isExternal = kind === "external";
  const sectionOptions = (sectionsQuery.data?.items ?? []).filter(
    (s) => (s.link_mode === "external") === isExternal,
  );
  const [slug, setSlug] = useState("");
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [icon, setIcon] = useState("LineChart");
  const [hint, setHint] = useState("");
  const [section, setSection] = useState(isExternal ? "external" : "insights");
  const [newSectionKey, setNewSectionKey] = useState("");
  const [newSectionLabel, setNewSectionLabel] = useState("");
  const [showNewSection, setShowNewSection] = useState(false);
  const [requiredGroups, setRequiredGroups] = useState<string[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  function toggleGroup(g: string) {
    setRequiredGroups((cur) =>
      cur.includes(g) ? cur.filter((x) => x !== g) : [...cur, g],
    );
  }

  async function createSection() {
    const key = newSectionKey.trim().toLowerCase();
    const label = newSectionLabel.trim();
    if (!key || !label) {
      setErr("New section needs both a key and a label");
      return;
    }
    setErr(null);
    try {
      await api.post("/api/nav-sections", {
        key,
        label,
        sort_order: 100,
        link_mode: "iframe",
      });
      await queryClient.invalidateQueries({ queryKey: ["nav-sections"] });
      setSection(key);
      setShowNewSection(false);
      setNewSectionKey("");
      setNewSectionLabel("");
      toast.success(`Section ${label} created`);
    } catch (ex) {
      setErr((ex as Error).message);
    }
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setErr(null);
    setSubmitting(true);
    try {
      await api.post("/api/iframe-sites", {
        slug,
        name,
        url,
        icon,
        hint: hint || null,
        section,
        enabled: true,
        required_groups: requiredGroups,
      });
      toast.success(`Site ${name} added`);
      queryClient.invalidateQueries({ queryKey: ["nav-sections"] });
      onSaved();
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{isExternal ? "Add external link" : "Add iframe site"}</CardTitle>
      </CardHeader>
      <CardContent>
        <form className="space-y-3 text-sm" onSubmit={handleSubmit}>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="text-xs font-medium text-muted-foreground">
                Slug
              </span>
              <input
                required
                pattern="[a-z0-9][a-z0-9_\-]{1,62}"
                value={slug}
                onChange={(e) => setSlug(e.target.value.toLowerCase())}
                placeholder="grafana-play"
                className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5 font-mono"
              />
              <span className="mt-0.5 block text-[10px] text-muted-foreground">
                {isExternal ? (
                  "Unique id for this link."
                ) : (
                  <>Mounts at <code>/i/{slug || "{slug}"}</code>.</>
                )}
              </span>
            </label>
            <label className="block">
              <span className="text-xs font-medium text-muted-foreground">
                Display name
              </span>
              <input
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Grafana Play"
                className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5"
              />
            </label>
          </div>
          <label className="block">
            <span className="text-xs font-medium text-muted-foreground">
              URL
            </span>
            <input
              required
              type="url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://play.grafana.org/"
              className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5"
            />
          </label>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="text-xs font-medium text-muted-foreground">
                Icon
              </span>
              <select
                value={icon}
                onChange={(e) => setIcon(e.target.value)}
                className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5"
              >
                {ALLOWED_ICONS.map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
              </select>
            </label>
            <label className="block">
              <span className="text-xs font-medium text-muted-foreground">
                Section
              </span>
              <select
                value={section}
                onChange={(e) => {
                  if (e.target.value === "__new__") {
                    setShowNewSection(true);
                    return;
                  }
                  setSection(e.target.value);
                }}
                className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5"
              >
                {sectionOptions.map((s) => (
                  <option key={s.key} value={s.key}>
                    {s.label}
                    {s.link_mode === "external" ? " (new tab)" : ""}
                  </option>
                ))}
                {sectionOptions.length === 0 &&
                  (isExternal ? (
                    <option value="external">External (new tab)</option>
                  ) : (
                    <>
                      <option value="workspace">Workspace</option>
                      <option value="platform">Platform</option>
                      <option value="insights">Insights</option>
                      <option value="operations">Operations</option>
                    </>
                  ))}
                {!isExternal && <option value="__new__">+ Add new section…</option>}
              </select>
            </label>
          </div>
          {showNewSection && (
            <div className="grid grid-cols-1 gap-2 rounded-md border border-border bg-muted/20 p-3 sm:grid-cols-3">
              <label className="block sm:col-span-1">
                <span className="text-xs font-medium text-muted-foreground">
                  Section key
                </span>
                <input
                  value={newSectionKey}
                  onChange={(e) =>
                    setNewSectionKey(e.target.value.toLowerCase())
                  }
                  placeholder="lakehouse"
                  pattern="[a-z0-9][a-z0-9_\-]{1,62}"
                  className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5 font-mono"
                />
              </label>
              <label className="block sm:col-span-1">
                <span className="text-xs font-medium text-muted-foreground">
                  Label
                </span>
                <input
                  value={newSectionLabel}
                  onChange={(e) => setNewSectionLabel(e.target.value)}
                  placeholder="Lakehouse"
                  className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5"
                />
              </label>
              <div className="flex items-end gap-2">
                <Button
                  type="button"
                  size="sm"
                  onClick={() => void createSection()}
                >
                  Create section
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => setShowNewSection(false)}
                >
                  Cancel
                </Button>
              </div>
              <p className="sm:col-span-3 text-[10px] text-muted-foreground">
                New sections open sites in-app as iframes. External stays a
                new-tab bookmark section.
              </p>
            </div>
          )}
          <label className="block">
            <span className="text-xs font-medium text-muted-foreground">
              Hint (optional)
            </span>
            <input
              value={hint}
              onChange={(e) => setHint(e.target.value)}
              placeholder="Try Grafana with public demo data"
              className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5"
            />
          </label>
          <fieldset className="block">
            <legend className="text-xs font-medium text-muted-foreground">
              Required groups (RBAC) — leave empty for everyone
              {groupsQuery.data?.source === "keycloak" && (
                <span className="ml-1 text-muted-foreground/70">
                  (synced from Keycloak)
                </span>
              )}
              {groupsQuery.data?.source === "fallback" && (
                <span className="ml-1 text-amber-700 dark:text-amber-400">
                  (static fallback — configure KEYCLOAK_ADMIN_* to sync)
                </span>
              )}
            </legend>
            <div className="mt-1 grid max-h-40 grid-cols-1 gap-1 overflow-y-auto rounded-md border border-border bg-background p-2 sm:grid-cols-2">
              {groupsQuery.isLoading && (
                <span className="text-[11px] text-muted-foreground">
                  Loading groups…
                </span>
              )}
              {!groupsQuery.isLoading && groupOptions.length === 0 && (
                <span className="text-[11px] text-muted-foreground">
                  No groups available.
                </span>
              )}
              {groupOptions.map((g) => {
                const checked = requiredGroups.includes(g);
                return (
                  <label
                    key={g}
                    className="flex items-start gap-2 rounded-sm p-1 hover:bg-muted"
                  >
                    <input
                      type="checkbox"
                      className="mt-0.5"
                      checked={checked}
                      onChange={() => toggleGroup(g)}
                    />
                    <span className="font-mono text-[11px] leading-tight">
                      {g}
                    </span>
                  </label>
                );
              })}
            </div>
          </fieldset>
          {err && (
            <div className="flex items-center gap-2 rounded border border-destructive/30 bg-destructive/10 p-2 text-xs text-destructive">
              <AlertTriangle className="h-3.5 w-3.5" />
              {err}
            </div>
          )}
          <div className="flex justify-end gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={onCancel}
              disabled={submitting}
            >
              Cancel
            </Button>
            <Button type="submit" size="sm" disabled={submitting}>
              {submitting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : "Save"}
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

/* ------------------------------------------------------------------ */
/* /admin/vault + /admin/keycloak — iframe mounts                       */
/* ------------------------------------------------------------------ */

function AdminIframe({ tool }: { tool: "vault" | "keycloak" | "stackgres" | "workspaces" }) {
  const query = useQuery({
    queryKey: ["admin-iframe", tool],
    queryFn: () => api.get<IframeInfo>(`/api/admin/${tool}/iframe`),
    retry: false,
  });

  const info = query.data ?? null;
  const { bridgeSrc, ready, reloadKey } = useThemeBridge(info?.base_url ?? "", info?.theme_sync);
  const err =
    query.error instanceof Error
      ? query.error.message
      : query.error
        ? String(query.error)
        : null;

  if (query.isLoading) {
    return (
      <div className="flex h-full min-h-0 items-center justify-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" />
        Loading {tool} embed…
      </div>
    );
  }

  if (err) {
    return (
      <Card>
        <CardContent className="space-y-2 p-6 text-sm">
          <p className="font-medium text-destructive">
            Failed to load {tool} embed:
          </p>
          <pre className="overflow-auto rounded bg-muted p-3 text-xs">
            {err}
          </pre>
          <p className="text-muted-foreground">
            Check that you have admin access and that the platform
            has <code>{tool.toUpperCase()}_ADMIN_URL</code>{" "}
            (or <code>VAULT_BASE_URL</code>) configured.
          </p>
        </CardContent>
      </Card>
    );
  }

  if ((!info || !info.base_url) && tool === "workspaces") {
    return (
      <Card>
        <CardContent className="space-y-2 p-6 text-sm">
          <p className="font-medium">Not deployed</p>
          <p className="text-muted-foreground">
            IDE workspaces appear here once Data Modeling is deployed.
          </p>
        </CardContent>
      </Card>
    );
  }

  if (!info || !info.base_url) {
    return (
      <Card>
        <CardContent className="space-y-2 p-6 text-sm">
          <p className="font-medium">Not configured</p>
          <p className="text-muted-foreground">
            The platform admin hasn&apos;t set{" "}
            <code>{tool.toUpperCase()}_ADMIN_URL</code> yet. Once it&apos;s
            set in the ConfigMap this page will mount the embedded{" "}
            {tool} UI here.
          </p>
        </CardContent>
      </Card>
    );
  }

  // Restore the inline iframe matching the legacy
  // ``data-platform-ui-core`` behaviour (``<iframe src="…" allow="…">``
  // with no ``sandbox`` attribute). Keycloak's admin console and
  // Vault's UI both render nested sandboxes internally; those nested
  // frames assume the parent is *not* cross-origin isolated. Adding
  // ``sandbox="allow-scripts allow-same-origin …"`` actually creates a
  // double-sandbox context — Chrome logs the sandbox-escape warning and
  // Keycloak's ``SearchEngineFactory`` fails to initialise its search
  // analyzer (the "null is not supported" error), while Vault's OIDC
  // popup handshake hangs on HTTP/2 stream errors.
  // The legacy UI doesn't sandbox these embeds at all and they work —
  // they get full origin via the browser, SSO cookies propagate to the
  // iframe and back, and the remote apps run in their natural context.
  return (
    <div className="flex h-full min-h-0 flex-col gap-2">
      <header className="flex shrink-0 items-center justify-between text-sm">
        <div>
          <span className="font-medium">{info.label ?? tool}</span>{" "}
          <span className="text-muted-foreground">
            — {info.hint ?? ""}
          </span>
        </div>
        <a
          href={info.base_url}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
        >
          Open in new tab <ExternalLink className="h-3 w-3" />
        </a>
      </header>
      <ThemeBridgeFrame key={bridgeSrc ?? "none"} src={bridgeSrc} />
      <LoadingFrame
        title={info.label ?? tool}
        src={ready ? info.base_url : undefined}
        reloadKey={reloadKey}
        wrapperClassName="relative min-h-0 flex-1 overflow-hidden rounded-md border border-border bg-card"
        allow="clipboard-read; clipboard-write"
        referrerPolicy="strict-origin-when-cross-origin"
      />
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Shared primitives                                                    */
/* ------------------------------------------------------------------ */

/* Edit dialog for an existing IframeSite row. Mirrors the
 * IframeSiteForm shape but PATCHes the row instead of POSTing a new one
 * and adds the ``required_groups`` multi-select that backs RBAC. */
function IframeSiteEditDialog({ site }: { site: IframeSiteRow }) {
  const queryClient = useQueryClient();
  const groupsQuery = useKeycloakGroups();
  const sectionsQuery = useNavSections();
  const groupOptions = groupsQuery.data?.items ?? [];
  const sectionOptions = sectionsQuery.data?.items ?? [];
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(site.name);
  const [url, setUrl] = useState(site.url);
  const [icon, setIcon] = useState(site.icon ?? "LineChart");
  const [hint, setHint] = useState(site.hint ?? "");
  const [section, setSection] = useState(site.section || "insights");
  const [requiredGroups, setRequiredGroups] = useState<string[]>(
    Array.isArray(site.required_groups) ? [...site.required_groups] : [],
  );
  const [err, setErr] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  // Reset the form whenever the dialog opens so a previous edit's
  // dirty state doesn't leak into the next one.
  useEffect(() => {
    if (!open) return;
    setName(site.name);
    setUrl(site.url);
    setIcon(site.icon ?? "LineChart");
    setHint(site.hint ?? "");
    setSection(site.section || "insights");
    setRequiredGroups(
      Array.isArray(site.required_groups) ? [...site.required_groups] : [],
    );
    setErr(null);
  }, [open, site]);

  const patch = useMutation({
    mutationFn: (payload: Record<string, unknown>) =>
      api.patch(`/api/iframe-sites/${site.id}`, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["admin-iframe-sites"] });
      queryClient.invalidateQueries({ queryKey: ["iframe-specs"] });
      queryClient.invalidateQueries({ queryKey: ["insights-specs"] });
      queryClient.invalidateQueries({ queryKey: ["nav-sections"] });
      toast.success(`Site ${site.name} updated`);
      setOpen(false);
    },
    onError: (e: Error) => setErr(e.message),
  });

  function toggleGroup(g: string) {
    setRequiredGroups((cur) =>
      cur.includes(g) ? cur.filter((x) => x !== g) : [...cur, g],
    );
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setErr(null);
    setSubmitting(true);
    try {
      await patch.mutateAsync({
        name,
        url,
        icon,
        hint: hint || null,
        section,
        required_groups: requiredGroups,
      });
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <Button
        variant="outline"
        size="sm"
        onClick={() => setOpen(true)}
        title={`Edit ${site.name}`}
      >
        <Pencil className="h-3.5 w-3.5" />
      </Button>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Edit iframe site</DialogTitle>
          <DialogDescription>
            <span className="font-mono">/i/{site.slug}</span> — update
            name, URL, icon, hint, section and required groups.
          </DialogDescription>
        </DialogHeader>
        <form className="space-y-3 text-sm" onSubmit={handleSubmit}>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="text-xs font-medium text-muted-foreground">
                Display name
              </span>
              <input
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Grafana Play"
                className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5"
              />
            </label>
            <label className="block">
              <span className="text-xs font-medium text-muted-foreground">
                URL
              </span>
              <input
                required
                type="url"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="https://play.grafana.org/"
                className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5"
              />
            </label>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="text-xs font-medium text-muted-foreground">
                Icon
              </span>
              <select
                value={icon}
                onChange={(e) => setIcon(e.target.value)}
                className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5"
              >
                {ALLOWED_ICONS.map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
              </select>
            </label>
            <label className="block">
              <span className="text-xs font-medium text-muted-foreground">
                Section
              </span>
              <select
                value={section}
                onChange={(e) => setSection(e.target.value)}
                className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5"
              >
                {sectionOptions.map((s) => (
                  <option key={s.key} value={s.key}>
                    {s.label}
                    {s.link_mode === "external" ? " (new tab)" : ""}
                  </option>
                ))}
                {sectionOptions.length === 0 && (
                  <>
                    <option value="workspace">Workspace</option>
                    <option value="platform">Platform</option>
                    <option value="insights">Insights</option>
                    <option value="operations">Operations</option>
                    <option value="external">External (new tab)</option>
                  </>
                )}
                {/* Keep current value selectable if it is not in the list yet. */}
                {section &&
                  !sectionOptions.some((s) => s.key === section) && (
                    <option value={section}>{section}</option>
                  )}
              </select>
            </label>
          </div>
          <label className="block">
            <span className="text-xs font-medium text-muted-foreground">
              Hint (optional)
            </span>
            <input
              value={hint}
              onChange={(e) => setHint(e.target.value)}
              placeholder="Try Grafana with public demo data"
              className="mt-1 block w-full rounded-md border border-border bg-background px-2 py-1.5"
            />
          </label>
          <fieldset className="block">
            <legend className="text-xs font-medium text-muted-foreground">
              Required groups (RBAC) — leave empty for everyone
              {groupsQuery.data?.source === "keycloak" && (
                <span className="ml-1 text-muted-foreground/70">
                  (synced from Keycloak)
                </span>
              )}
            </legend>
            <div className="mt-1 grid max-h-40 grid-cols-1 gap-1 overflow-y-auto rounded-md border border-border bg-background p-2 sm:grid-cols-2">
              {groupsQuery.isLoading && (
                <span className="text-[11px] text-muted-foreground">
                  Loading groups…
                </span>
              )}
              {groupOptions.map((g) => {
                const checked = requiredGroups.includes(g);
                return (
                  <label
                    key={g}
                    className="flex items-start gap-2 rounded-sm p-1 hover:bg-muted"
                  >
                    <input
                      type="checkbox"
                      className="mt-0.5"
                      checked={checked}
                      onChange={() => toggleGroup(g)}
                    />
                    <span className="font-mono text-[11px] leading-tight">
                      {g}
                    </span>
                  </label>
                );
              })}
              {/* Preserve selections that are not in the current list. */}
              {requiredGroups
                .filter((g) => !groupOptions.includes(g))
                .map((g) => (
                  <label
                    key={g}
                    className="flex items-start gap-2 rounded-sm p-1 hover:bg-muted"
                  >
                    <input
                      type="checkbox"
                      className="mt-0.5"
                      checked
                      onChange={() => toggleGroup(g)}
                    />
                    <span className="font-mono text-[11px] leading-tight">
                      {g}
                    </span>
                  </label>
                ))}
            </div>
            <p className="mt-1 text-[10px] text-muted-foreground">
              Users must belong to at least one of the selected groups.
              Admins always see this entry regardless of group membership.
            </p>
          </fieldset>
          {err && (
            <div className="flex items-center gap-2 rounded border border-destructive/30 bg-destructive/10 p-2 text-xs text-destructive">
              <AlertTriangle className="h-3.5 w-3.5" />
              {err}
            </div>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setOpen(false)}
              disabled={submitting}
            >
              Cancel
            </Button>
            <Button type="submit" size="sm" disabled={submitting}>
              {submitting ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                "Save"
              )}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function AdminToolCard({
  title,
  desc,
  to,
  icon: Icon,
  className,
}: {
  title: string;
  desc: string;
  to: string;
  icon: LucideIcon;
  className?: string;
}) {
  return (
    <Link
      to={to}
      className={`block rounded-md border border-border p-4 transition-colors hover:border-primary hover:bg-muted/50 ${className ?? ""}`}
    >
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Icon className="h-4 w-4 text-muted-foreground" />
          <span className="font-medium">{title}</span>
        </div>
        <span className="text-xs text-muted-foreground">→</span>
      </div>
      <p className="mt-1 text-sm text-muted-foreground">{desc}</p>
    </Link>
  );
}
