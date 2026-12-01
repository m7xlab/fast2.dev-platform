import { lazy, Suspense, useEffect, useRef } from "react";
import { useParams, Link, useSearchParams } from "react-router-dom";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft, Loader2, AlertTriangle, Database, Clock, CheckCircle2,
  FileSearch, ShieldCheck, Play,
  ListChecks, Layers, Activity, Table as TableIcon,
  FlaskConical, GitBranch, Cog, Code2, Hourglass, Bell,
} from "lucide-react";
import { Card } from "@/components/Card";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { api } from "@/lib/api";
import {
  cn,
  formatDateRelative,
  formatDateShort,
} from "@/lib/utils";
import { useCapabilities } from "@/stores/auth";
import { ScheduleEditor } from "@/components/ScheduleEditor";
import { OverviewPanel } from "@/routes/quality/OverviewPanel";
import { AlertsPanel } from "@/routes/quality/AlertsPanel";
import { TestsPanel } from "@/routes/quality/TestsPanel";
import { SchemaDriftPanel } from "@/routes/quality/SchemaDriftPanel";
import { AnomaliesPanel } from "@/routes/quality/AnomaliesPanel";
import { TableSamplesPanel } from "@/routes/quality/TableSamplesPanel";
const F2dqSpa = lazy(() =>
  import("@/routes/quality/spa/Spa").then((m) => ({ default: m.Spa })),
);
import {
  type RegenStatus,
  isRegenRunning,
  regenLiveState,
} from "@/routes/quality/regenStatus";

interface QualityProjectFull {
  name: string;
  path: string;
  enabled: boolean;
  cron: string;
  schedule_enabled: boolean;
  last_run_at: string | null;
  last_status: string;
  last_error?: string | null;
  waiting_for_data?: boolean;
  status_message?: string | null;
  alert_count: number;
  schema_drift_count: number;
  test_count: number;
}

/**
 * Detail page for /f2dq/:name (alias /data-quality/:name).
 *
 * Surfaces the project meta + last run history so the "Open" link works
 * end-to-end without 404ing. The data fetched underneath comes from the
 * canonical ``/api/f2dq/projects/<name>`` endpoint.
 */
export function QualityProjectDetail() {
  const { name = "" } = useParams<{ name: string }>();

  // All hooks must be called before any early return — see
  // https://react.dev/reference/react/useState#caveats ("Rendered
  // fewer hooks than expected" / React error #310). The previous
  // version of this file called useSearchParams + useQueryClient +
  // useMutation AFTER the loading/error early returns; that gave
  // 3 hooks on the first render and 6 on the second, which
  // tripped React's hook-order invariant.  They are declared at
  // the top so the hook count is stable across renders.
  const [searchParams, setSearchParams] = useSearchParams();
  const qc = useQueryClient();
  // RBAC — "Run now" is a run capability (Administrators + Users);
  // Viewers only get the read-only detail view. Hooks stay above the
  // early returns (React #310).
  const { canRun } = useCapabilities();
  const regen = useMutation({
    mutationFn: () =>
      api.post(
        `/api/f2dq/projects/${encodeURIComponent(name)}/regenerate`,
        {},
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["quality-project-status", name] });
      setTimeout(() => {
        qc.invalidateQueries({ queryKey: ["f2dq-overview", name] });
        qc.invalidateQueries({ queryKey: ["f2dq-monitored", name] });
        qc.invalidateQueries({ queryKey: ["f2dq-table-samples", name] });
        qc.invalidateQueries({ queryKey: ["quality-project", name] });
        qc.invalidateQueries({ queryKey: ["quality-projects"] });
      }, 2_000);
    },
  });

  const project = useQuery({
    queryKey: ["quality-project", name],
    queryFn: () =>
      api.get<QualityProjectFull>(
        `/api/f2dq/projects/${encodeURIComponent(name)}`,
      ),
    enabled: Boolean(name),
    // Keep project meta fresh while generating so last_status flips
    // off "running" after unlock.
    refetchInterval: (q) =>
      q.state.data?.last_status === "running" || regen.isPending ? 2000 : false,
  });

  // Always fetch regen-status on mount / deep link so an in-flight
  // regen (last_status=running from DB) immediately drives the
  // generating overlay — never a broken empty SPA. Keep polling
  // while running; stop on success/error.
  const status = useQuery({
    queryKey: ["quality-project-status", name],
    queryFn: () =>
      api.get<RegenStatus>(
        `/api/f2dq/projects/${encodeURIComponent(name)}/regen-status`,
      ),
    enabled: Boolean(name),
    refetchInterval: (q) => {
      if (regen.isPending) return 2000;
      if (isRegenRunning(q.state.data, project.data?.last_status)) return 2000;
      return false;
    },
  });

  if (project.isLoading) {
    return (
      <div className="flex h-full items-center justify-center py-24">
        <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (project.isError || !project.data) {
    return (
      <div className="space-y-4">
        <Button asChild variant="ghost" size="sm">
          <Link to="/f2dq">
            <ArrowLeft className="mr-1.5 h-3.5 w-3.5" />
            Back to projects
          </Link>
        </Button>
        <Card className="border-destructive/40 bg-destructive/5 p-8 text-center">
          <AlertTriangle className="mx-auto h-6 w-6 text-destructive" />
          <h2 className="mt-3 text-base font-medium">Project not found</h2>
          <p className="mt-1 text-sm text-muted-foreground">
            We couldn't load{" "}
            <code className="font-mono text-xs">{name}</code>. It may have
            been removed from{" "}
            <code className="font-mono text-xs">/data/projects</code>.
          </p>
        </Card>
      </div>
    );
  }

  const p = project.data;
  const s = regenLiveState(status.data, p.last_status);
  const generating = isRegenRunning(status.data, p.last_status);

  const tone =
    s === "success"
      ? "success"
      : s === "error"
      ? "destructive"
      : s === "running" || s === "waiting_for_data"
      ? "info"
      : "neutral";

  // Tab routing via ?tab=<id>.  The first four tabs render the themed
  // panels; the rest mount the re-themed SPA sub-components (which
  // carry the f2dq SPA logic — echarts metric charts, dagre
  // lineage graph, react-table alerts/tests/tables).
  const tab = searchParams.get("tab") ?? "overview";
  const setTab = (id: string) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        for (const k of ["model", "section", "type", "test"]) next.delete(k);
        if (id === "overview") next.delete("tab");
        else next.set("tab", id);
        return next;
      },
      { replace: true },
    );

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* ─── header ──────────────────────────────────────────────── */}
      <header className="flex items-center justify-between gap-3 border-b border-border bg-card/30 px-6 py-3">
        <div className="flex min-w-0 flex-1 items-center gap-3">
          <Button asChild variant="ghost" size="sm">
            <Link to="/f2dq">
              <ArrowLeft className="mr-1.5 h-3.5 w-3.5" />
              Projects
            </Link>
          </Button>
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Database className="h-4 w-4 shrink-0 text-primary" />
              <h1 className="truncate text-base font-semibold tracking-tight">
                {p.name}
              </h1>
              <Badge tone={tone} className="shrink-0">
                {generating && (
                  <Loader2 className="mr-1 h-3 w-3 animate-spin" />
                )}
                {s === "waiting_for_data" && <Hourglass className="mr-1 h-3 w-3" />}
                {s === "waiting_for_data" ? "No data yet" : s}
              </Badge>
            </div>
            <p className="truncate text-xs text-muted-foreground">
              {p.last_run_at ? `Last run ${formatDateRelative(p.last_run_at)}` : "Never run"}
              {" · "}
              {p.schedule_enabled === false ? "manual only" : <span className="font-mono">{p.cron}</span>}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {canRun && (
            <Button
              size="sm"
              onClick={() => regen.mutate()}
              disabled={regen.isPending || generating}
              title="Re-run the f2dq engine now (Administrators + Users)"
            >
              {regen.isPending || generating ? (
                <>
                  <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                  {generating ? "Generating…" : "Queued…"}
                </>
              ) : (
                <>
                  <Play className="mr-1.5 h-3.5 w-3.5" />
                  Run now
                </>
              )}
            </Button>
          )}
        </div>
      </header>

      {s === "waiting_for_data" && !generating && (
        <div
          className="flex items-start gap-2 border-b border-info/30 bg-info/10 px-6 py-2 text-xs text-info"
          data-testid="f2dq-waiting-message"
        >
          <Hourglass className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>{status.data?.error || p.status_message || p.last_error}</span>
        </div>
      )}

      {/* While generating: lock the half-built SPA behind a clear
          overlay (also covers refresh / deep-link into a running regen). */}
      {generating ? (
        <GeneratingOverlay startedAt={status.data?.started_at || p.last_run_at} />
      ) : (
      <div className="grid min-h-0 flex-1 grid-cols-1 grid-rows-[auto_minmax(0,1fr)] overflow-hidden lg:grid-cols-[224px_minmax(0,1fr)] lg:grid-rows-1">
        {/* ─── left navigation sidebar ──────────────────────────── */}
        <aside
          className="flex min-h-0 min-w-0 flex-col overflow-hidden border-b border-border bg-card/50 text-foreground lg:border-b-0 lg:border-r"
          data-dev-hint="f2dq-sidebar"
        >
          <nav
            className="flex gap-1 overflow-x-auto p-3 lg:block lg:flex-1 lg:overflow-y-auto"
            data-dev-hint="f2dq-sidebar-nav"
          >
            <SidebarSectionLabel>Insights</SidebarSectionLabel>
            <SidebarTab id="overview"  tab={tab} setTab={setTab} icon={ShieldCheck}  label="Overview"     />
            <SidebarTab id="alerts"    tab={tab} setTab={setTab} icon={Bell}          label="Alerts"       />
            <SidebarTab id="schema"    tab={tab} setTab={setTab} icon={Layers}        label="Schema drift" />
            <SidebarTab id="anomalies" tab={tab} setTab={setTab} icon={Activity}      label="Anomalies"    />
            <SidebarTab id="samples"   tab={tab} setTab={setTab} icon={ListChecks}    label="Samples"      />

            <div className="mx-2 my-2 border-t border-border lg:my-3" aria-hidden />

            <SidebarSectionLabel>Explorer</SidebarSectionLabel>
            <SidebarTab id="tables"   tab={tab} setTab={setTab} icon={TableIcon}     label="Tables"   />
            <SidebarTab id="tests"    tab={tab} setTab={setTab} icon={FlaskConical}   label="Tests"    />
            <SidebarTab id="lineage"  tab={tab} setTab={setTab} icon={GitBranch}     label="Lineage"  />
            <SidebarTab id="macros"   tab={tab} setTab={setTab} icon={Code2}         label="Macros"   />
            <SidebarTab id="settings" tab={tab} setTab={setTab} icon={Cog}           label="Settings" />
          </nav>

          {/* ─── project meta (last run / counts / schedule) ───── */}
          <div
            className="hidden space-y-2 border-t border-border bg-transparent p-3 text-xs lg:block"
            data-dev-hint="f2dq-sidebar-meta"
          >
            <MetaRow icon={Clock} label="Last run">
              <span className="text-foreground">
                {formatDateRelative(p.last_run_at) || "never"}
              </span>
              {p.last_run_at && (
                <span className="block font-mono text-[10px] text-muted-foreground">
                  {formatDateShort(p.last_run_at)}
                </span>
              )}
            </MetaRow>
            <MetaRow icon={CheckCircle2} label="Counts">
              <span className="flex items-center gap-2 text-foreground">
                <span><b>{p.alert_count}</b> <span className="text-muted-foreground">alerts</span></span>
                <span><b>{p.schema_drift_count}</b> <span className="text-muted-foreground">drift</span></span>
                <span><b>{p.test_count}</b> <span className="text-muted-foreground">tests</span></span>
              </span>
            </MetaRow>
            <MetaRow icon={FileSearch} label="Schedule">
              {/* Schedule is an in-project parameter (Part 2b): the
                  sidebar shows the persisted cron + enabled state and
                  Administrators can edit it inline (require_admin is
                  enforced server-side on PATCH /settings). */}
              <div className="px-1">
              <ScheduleEditor
                  feature="f2dq"
                  projectName={p.name}
                  cron={p.cron}
                  scheduleEnabled={p.schedule_enabled}
                  variant="card"
                  compact
                />
              </div>
            </MetaRow>
          </div>
        </aside>

        {/* ─── main content area ────────────────────────────────── */}
        <div className="flex min-h-0 flex-col overflow-hidden">
          <div className="min-h-0 flex-1 overflow-y-auto p-6">
            {tab === "overview"  && <OverviewPanel />}
            {tab === "alerts"    && <AlertsPanel />}
            {tab === "schema"    && <SchemaDriftPanel />}
            {tab === "anomalies" && <AnomaliesPanel />}
            {tab === "samples"   && <TableSamplesPanel />}
            {tab === "tests"     && <TestsPanel />}
            {(tab === "tables" || tab === "lineage" ||
              tab === "macros" || tab === "settings") && (
              <F2dqSpaMount name={p.name} initialTab={tab} />
            )}

            {p.last_error && s === "error" && (
              <Card className="mt-4 border-destructive/40 bg-destructive/5 p-4">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-sm font-medium text-destructive">
                    Last run error
                  </h3>
                  <Badge tone="destructive" className="text-[10px]">
                    stderr
                  </Badge>
                </div>
                <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words font-mono text-xs text-foreground/80">
                  {status.data?.error || p.last_error}
                </pre>
              </Card>
            )}
          </div>
        </div>
      </div>
      )}
    </div>
  );
}

function GeneratingOverlay({ startedAt }: { startedAt?: string | null }) {
  return (
    <div
      className="flex min-h-0 flex-1 flex-col items-center justify-center gap-4 bg-gradient-to-b from-card/40 to-background px-6 py-16"
      data-testid="f2dq-generating-overlay"
      role="status"
      aria-live="polite"
    >
      <div className="relative flex h-16 w-16 items-center justify-center">
        <span className="absolute inset-0 animate-ping rounded-full bg-primary/20" />
        <span className="absolute inset-2 animate-pulse rounded-full bg-primary/15" />
        <Loader2 className="relative h-8 w-8 animate-spin text-primary" />
      </div>
      <div className="max-w-md text-center">
        <h2 className="text-lg font-semibold tracking-tight">
          Generating fresh quality data…
        </h2>
        <p className="mt-2 text-sm text-muted-foreground">
          dbt parse and f2dq exports are running. Open and Run stay locked
          until this finishes so you never land on a half-built view.
        </p>
        {startedAt && (
          <p className="mt-3 font-mono text-xs text-muted-foreground">
            started {formatDateRelative(startedAt)}
          </p>
        )}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/*  Sidebar helpers — f2dq left rail (themed)                */
/* ------------------------------------------------------------------ */

type TabId =
  | "overview" | "alerts" | "schema" | "anomalies" | "samples"
  | "tables" | "tests" | "lineage" | "macros" | "settings";

/**
 * Single nav button in the left sidebar.  Active state shows a
 * coloured left bar + accent fill so the user can see which
 * panel is mounted; the colours come from the ``--sidebar-*``
 * token set.
 *
 * Below ``lg`` the rail is a horizontal chip strip, so the
 * button becomes ``inline-flex w-auto whitespace-nowrap`` and the
 * active indicator bar rotates to sit *under* the chip instead of
 * to its left.
 */
function SidebarTab({
  id, tab, setTab, icon: Icon, label,
}: {
  id: TabId;
  tab: string;
  setTab: (id: string) => void;
  icon: React.ComponentType<{ className?: string }>;
  label: string;
}) {
  const isActive = tab === id;
  const ref = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (isActive) ref.current?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [isActive]);
  return (
    <button
      ref={ref}
      type="button"
      onClick={() => setTab(id)}
      data-dev-hint={`f2dq-tab-${id}`}
      title={label}
      className={cn(
        "group inline-flex w-auto shrink-0 items-center gap-2 whitespace-nowrap rounded-md px-2.5 py-2 text-left text-sm font-medium transition-colors lg:flex lg:w-full",
        isActive
          ? "bg-primary/10 text-primary"
          : "text-muted-foreground hover:bg-muted hover:text-foreground",
      )}
    >
      <span
        className={cn(
          "h-0.5 w-4 rounded-full transition-colors lg:h-4 lg:w-0.5",
          isActive ? "bg-primary" : "bg-transparent",
        )}
        aria-hidden
      />
      <Icon className="h-4 w-4 shrink-0 opacity-80 group-hover:opacity-100" />
      <span className="truncate">{label}</span>
    </button>
  );
}

/**
 * Small uppercase section divider used to group Insights tabs
 * from Explorer tabs in the left rail.
 *
 * Hidden below ``lg`` because a horizontal chip strip has
 * no room for two text dividers; the grouping is carried by the
 * vertical rule between the two groups instead.
 */
function SidebarSectionLabel({ children }: { children: React.ReactNode }) {
  return (
    <p className="hidden px-2 pb-1.5 pt-2 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground lg:block">
      {children}
    </p>
  );
}

/**
 * One row of project meta at the bottom of the left sidebar
 * (last run, counts, schedule, path).  Uses ``text-sidebar-*``
 * tokens so the meta panel reads as part of the sidebar rather
 * than a separate card.
 */
function MetaRow({
  icon: Icon, label, children,
}: {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-start gap-2">
      <Icon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground" />
      <div className="min-w-0 flex-1">
        <p className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
          {label}
        </p>
        <div className="text-[11px]">{children}</div>
      </div>
    </div>
  );
}

/**
 * Mounts the re-themed SPA inside the themed shell, but only on
 * the "spa-backed" tabs.  The SPA is the existing forked
 * f2dq SPA (already at ``frontend/src/routes/quality/spa/``);
 * Its colours use Tailwind tokens.  The
 * ``initialTab`` prop is forwarded to the inner HashRouter so the
 * correct sub-page (tables/tests/lineage/…) is rendered first.
 */
function F2dqSpaMount({
  name,
  initialTab,
}: {
  name: string;
  initialTab: string;
}) {
  return (
    <div
      data-dev-hint={`f2dq-spa-mount-${initialTab}`}
      className="min-w-0"
    >
      {/* The name MUST be passed down.  Previously this
          component took `name` + `initialTab` props and threw both
          away, rendering <F2dqSpa /> which read useParams() — empty
          at /f2dq/:name?tab=… — so every artefact fetch resolved to
          /api/f2dq/projects//… and 404'd. */}
      <Suspense
        fallback={
          <div className="flex items-center gap-2 py-16 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            Loading…
          </div>
        }
      >
        <F2dqSpa name={name} />
      </Suspense>
    </div>
  );
}
