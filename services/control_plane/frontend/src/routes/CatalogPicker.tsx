import { useQuery } from "@tanstack/react-query";
import { RefreshCw, AlertTriangle, Database } from "lucide-react";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { Badge } from "@/components/Badge";
import { api } from "@/lib/api";
import { EmptyState } from "@/routes/catalog/EmptyState";
import { ProjectCard, type CatalogProject } from "@/routes/catalog/ProjectCard";

/**
 * Project picker for /f2dc (Data Catalog).
 *
 * Layout:
 *   - Header: title + subtitle + Refresh ghost button.
 *   - Loading: 6 skeleton cards in the grid.
 *   - Empty: EmptyState with CTA → /dbt/init.
 *   - Error: friendly error card with retry button.
 *   - Populated: 1/2/3-column responsive grid of ProjectCard.
 *
 * Mirrors QualityPicker.tsx but points at /api/f2dc/* and adds
 * the f2dc fork badge next to the page title.
 */
export function CatalogPicker() {
  const projects = useQuery({
    queryKey: ["catalog-projects"],
    queryFn: () => api.get<CatalogProject[]>("/api/f2dc/projects"),
    refetchInterval: 30_000,
  });

  const list = projects.data ?? [];

  return (
    <div className="space-y-6 p-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <Database className="h-5 w-5 shrink-0 text-primary" />
            <h1 className="text-xl font-semibold tracking-tight">
              Data Catalog
            </h1>
            <Badge tone="info" className="hidden sm:inline-flex">
              f2dc
            </Badge>
          </div>
          <p className="text-sm text-muted-foreground">
            fast2.dev Catalog — model browser, ERD, and column-level
            lineage for every dbt project.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span className="text-xs text-muted-foreground tabular-nums">
            {list.length} {list.length === 1 ? "project" : "projects"}
          </span>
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
              : "Unknown error while fetching /api/f2dc/projects."}
          </p>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              projects.refetch();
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

      {!projects.isLoading && !projects.isError && list.length === 0 && (
        <EmptyState />
      )}

      {!projects.isLoading && !projects.isError && list.length > 0 && (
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