import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { RefreshCw, AlertTriangle, ShieldCheck, Search, LayoutGrid, Rows3, X } from "lucide-react";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { Badge } from "@/components/Badge";
import { toast } from "@/components/Toast";
import { api } from "@/lib/api";
import { EmptyState } from "@/routes/quality/EmptyState";
import { ProjectCard, type QualityProject } from "@/routes/quality/ProjectCard";
import { useAuth } from "@/stores/auth";
import { cn } from "@/lib/utils";
import { ProjectTable, projectStatusKey } from "@/routes/quality/ProjectRow";

type StatusFilter = "all" | "issues" | "success" | "error" | "running" | "never";
type SortKey = "name" | "alerts" | "last_run";
type ViewMode = "grid" | "table";

const STATUS_FILTERS: { id: StatusFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "issues", label: "With issues" },
  { id: "success", label: "OK" },
  { id: "error", label: "Failed" },
  { id: "running", label: "Running" },
  { id: "never", label: "Never run" },
];

const VIEW_KEY = "f2dq.picker.view";

function readView(): ViewMode | null {
  try {
    const v = window.localStorage.getItem(VIEW_KEY);
    return v === "grid" || v === "table" ? v : null;
  } catch {
    return null;
  }
}

function matchesStatus(p: QualityProject, f: StatusFilter): boolean {
  if (f === "all") return true;
  const key = projectStatusKey(p);
  if (f === "issues") return key === "error" || (p.alert_count ?? 0) > 0 || (p.schema_drift_count ?? 0) > 0;
  if (f === "running") return key === "running";
  if (f === "never") return key === "never" || key === "waiting_for_data";
  return key === f;
}

/**
 * Project picker for /data-quality.
 *
 * Layout:
 *   - Header: title + subtitle + Refresh ghost button.
 *   - Loading: 6 skeleton cards in the grid.
 *   - Empty: EmptyState with CTA → /dbt/init.
 *   - Error: friendly error card with retry button.
 *   - Populated: 1/2/3-column responsive grid of ProjectCard.
 *
 * Replaces the legacy DataQuality.tsx as the default /data-quality view.
 * Legacy page is preserved at /dq.
 */
const NotificationSettingsButton = lazy(() =>
  import("@/routes/quality/NotificationSettings").then((m) => ({
    default: m.NotificationSettingsButton,
  })),
);

export function QualityPicker() {
  const isAdmin = useAuth((s) => Boolean(s.user?.is_admin));
  const projects = useQuery({
    queryKey: ["quality-projects"],
    queryFn: () => api.get<QualityProject[]>("/api/f2dq/projects"),
    refetchInterval: 30_000,
  });

  const all = projects.data ?? [];
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [sort, setSort] = useState<SortKey>("name");
  const [view, setView] = useState<ViewMode | null>(readView);
  const effectiveView: ViewMode = view ?? (all.length > 9 ? "table" : "grid");
  useEffect(() => {
    if (!view) return;
    try {
      window.localStorage.setItem(VIEW_KEY, view);
    } catch {
      /* storage unavailable */
    }
  }, [view]);

  const counts = useMemo(() => {
    const c: Record<StatusFilter, number> = { all: 0, issues: 0, success: 0, error: 0, running: 0, never: 0 };
    for (const p of all) for (const f of STATUS_FILTERS) if (matchesStatus(p, f.id)) c[f.id] += 1;
    return c;
  }, [all]);

  const list = useMemo(() => {
    const q = query.trim().toLowerCase();
    const filtered = all.filter(
      (p) => matchesStatus(p, statusFilter) && (!q || p.name.toLowerCase().includes(q)),
    );
    const sorted = [...filtered];
    if (sort === "alerts") {
      sorted.sort(
        (a, b) =>
          (b.alert_count ?? 0) + (b.schema_drift_count ?? 0) - ((a.alert_count ?? 0) + (a.schema_drift_count ?? 0)) ||
          a.name.localeCompare(b.name),
      );
    } else if (sort === "last_run") {
      sorted.sort((a, b) => (b.last_run_at ?? "").localeCompare(a.last_run_at ?? "") || a.name.localeCompare(b.name));
    } else {
      sorted.sort((a, b) => a.name.localeCompare(b.name));
    }
    return sorted;
  }, [all, query, statusFilter, sort]);

  return (
    <div className="space-y-6 p-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-5 w-5 shrink-0 text-primary" />
            <h1 className="text-xl font-semibold tracking-tight">
              Data Quality
            </h1>
            <Badge tone="info" className="hidden sm:inline-flex">
              f2dq
            </Badge>
          </div>
          <p className="text-sm text-muted-foreground">
            fast2.dev Data Quality — freshness, volume, and anomaly checks
            for dbt projects enrolled with{" "}
            <code className="rounded bg-muted px-1 py-0.5 font-mono text-[11px]">
              DATA_QUALITY: &apos;True&apos;
            </code>
            .
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="whitespace-nowrap text-xs text-muted-foreground tabular-nums">
            {all.length} {all.length === 1 ? "project" : "projects"}
          </span>
          {isAdmin && (
            <Suspense fallback={null}>
              <NotificationSettingsButton />
            </Suspense>
          )}
          <Button
            variant="outline"
            size="sm"
            onClick={() => projects.refetch()}
            disabled={projects.isFetching}
          >
            <RefreshCw
              className={`mr-1.5 h-3.5 w-3.5 ${
                projects.isFetching ? "animate-spin" : ""
              }`}
            />
            Refresh
          </Button>
        </div>
      </header>

      {projects.isError && (
        <Card className="flex flex-col items-center gap-3 border-destructive/40 bg-destructive/5 p-8 text-center">
          <AlertTriangle className="h-6 w-6 text-destructive" />
          <h2 className="text-base font-medium">Couldn't load projects</h2>
          <p className="max-w-md text-sm text-muted-foreground">
            {projects.error instanceof Error
              ? projects.error.message
              : "Unknown error while fetching /api/f2dq/projects."}
          </p>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              projects.refetch();
              toast.info("Retrying…");
            }}
          >
            Retry
          </Button>
        </Card>
      )}

      {projects.isLoading && (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          {Array.from({ length: 6 }).map((_, i) => (
            <SkeletonCard key={i} />
          ))}
        </div>
      )}

      {!projects.isLoading && !projects.isError && all.length === 0 && (
        <EmptyState />
      )}

      {!projects.isLoading && !projects.isError && all.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative w-full sm:w-64">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter projects…"
              aria-label="Filter projects by name"
              className="h-8 w-full rounded-md border border-border bg-background pl-8 pr-3 text-sm outline-none placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring"
            />
          </div>
          <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Filter by status">
            {STATUS_FILTERS.map((f) => (
              <button
                key={f.id}
                type="button"
                onClick={() => setStatusFilter(f.id)}
                aria-pressed={statusFilter === f.id}
                className={cn(
                  "inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors",
                  statusFilter === f.id
                    ? "border-primary/40 bg-primary/10 text-primary"
                    : "border-border text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                {f.label}
                <span className="tabular-nums opacity-70">{counts[f.id]}</span>
              </button>
            ))}
          </div>
          <div className="ml-auto flex items-center gap-2">
            <select
              value={sort}
              onChange={(e) => setSort(e.target.value as SortKey)}
              aria-label="Sort projects"
              className="h-8 rounded-md border border-border bg-background px-2 text-xs text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <option value="name">Sort: name</option>
              <option value="alerts">Sort: most issues</option>
              <option value="last_run">Sort: last run</option>
            </select>
            <div className="flex rounded-md border border-border p-0.5" role="group" aria-label="View mode">
              <button
                type="button"
                onClick={() => setView("grid")}
                aria-pressed={effectiveView === "grid"}
                title="Card view"
                className={cn(
                  "inline-flex h-6 w-7 items-center justify-center rounded",
                  effectiveView === "grid" ? "bg-muted text-foreground" : "text-muted-foreground hover:text-foreground",
                )}
              >
                <LayoutGrid className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                onClick={() => setView("table")}
                aria-pressed={effectiveView === "table"}
                title="Table view"
                className={cn(
                  "inline-flex h-6 w-7 items-center justify-center rounded",
                  effectiveView === "table" ? "bg-muted text-foreground" : "text-muted-foreground hover:text-foreground",
                )}
              >
                <Rows3 className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        </div>
      )}

      {!projects.isLoading && !projects.isError && all.length > 0 && list.length === 0 && (
        <Card className="flex flex-col items-center gap-2 p-8 text-center">
          <p className="text-sm text-muted-foreground">No projects match the current filters.</p>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              setQuery("");
              setStatusFilter("all");
            }}
          >
            <X className="mr-1.5 h-3.5 w-3.5" />
            Clear filters
          </Button>
        </Card>
      )}

      {!projects.isLoading && !projects.isError && list.length > 0 && effectiveView === "table" && (
        <ProjectTable projects={list} />
      )}

      {!projects.isLoading && !projects.isError && list.length > 0 && effectiveView === "grid" && (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          {list.map((p) => (
            <ProjectCard key={p.name} project={p} />
          ))}
        </div>
      )}
    </div>
  );
}

function SkeletonCard() {
  return (
    <Card className="flex flex-col gap-4 p-5">
      <div className="flex items-start justify-between gap-3">
        <div className="flex-1 space-y-2">
          <div className="h-4 w-1/3 animate-pulse rounded bg-muted" />
          <div className="h-3 w-1/2 animate-pulse rounded bg-muted" />
        </div>
        <div className="h-5 w-16 animate-pulse rounded-full bg-muted" />
      </div>
      <div className="grid grid-cols-3 gap-3 rounded-md border border-border p-3">
        {Array.from({ length: 3 }).map((_, i) => (
          <div key={i} className="space-y-1.5">
            <div className="h-3 w-10 animate-pulse rounded bg-muted" />
            <div className="h-5 w-8 animate-pulse rounded bg-muted" />
          </div>
        ))}
      </div>
      <div className="flex items-center justify-between">
        <div className="h-3 w-24 animate-pulse rounded bg-muted" />
        <div className="flex gap-2">
          <div className="h-8 w-20 animate-pulse rounded bg-muted" />
          <div className="h-8 w-16 animate-pulse rounded bg-muted" />
        </div>
      </div>
    </Card>
  );
}
