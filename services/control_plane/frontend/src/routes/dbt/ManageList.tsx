/**
 * ManageList — the /dbt/manage landing page: enriched project cards
 * (owner, dates, level, manifest stat chips, feature badges) with the
 * standard ``space-y-6 p-6`` content gutter.
 */
import { Link } from "react-router-dom";
import {
  CalendarClock,
  Database,
  GitBranch,
  Layers3,
  ListChecks,
  PencilRuler,
  Plus,
  RefreshCw,
  Sprout,
  Users,
} from "lucide-react";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { cn } from "@/lib/utils";
import { useProjectList, useRepoRefresh, useValidationSummaries } from "./api";
import { FEATURE_META } from "./forms/fields";

function LevelBadge({ level }: { level: string | null }) {
  const tone =
    level === "platinum" ? "warning" : level === "gold" ? "success" : level === "silver" ? "info" : "neutral";
  return <Badge tone={tone}>{level || "—"}</Badge>;
}

function ValidationBadge({ status, errors, warnings }: { status?: string; errors?: number; warnings?: number }) {
  if (!status) return null;
  if (status === "clean") return <Badge tone="success">valid</Badge>;
  if (status === "warnings") return <Badge tone="warning">{warnings} warning{warnings === 1 ? "" : "s"}</Badge>;
  return <Badge tone="destructive">{errors} error{errors === 1 ? "" : "s"}</Badge>;
}

export function ManageList() {
  const { data: projects, isLoading, error, refetch } = useProjectList();
  const refresh = useRepoRefresh();
  const validations = useValidationSummaries();

  return (
    <div className="space-y-6 p-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold text-foreground">dbt Project Management</h1>
          <p className="text-sm text-muted-foreground">
            Manage dbt projects and initiate new ones via the wizard.
          </p>
        </div>
        <div className="flex gap-2">
          <Button
            variant="outline"
            onClick={() => refresh.mutate(undefined, { onSuccess: () => refetch() })}
            disabled={refresh.isPending}
          >
            <RefreshCw className={cn("mr-1.5 h-3.5 w-3.5", refresh.isPending && "animate-spin")} /> Refresh repository
          </Button>
          <Button asChild>
            <Link to="/dbt/new">
              <Plus className="mr-1.5 h-3.5 w-3.5" /> New project
            </Link>
          </Button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
          {(error as Error).message}
        </div>
      )}
      {isLoading && (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          {[...Array(3)].map((_, i) => (
            <div key={i} className="h-48 animate-pulse rounded-lg border border-border bg-card" />
          ))}
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        {(projects ?? []).map((p) => {
          const val = validations.data?.projects?.[p.project_name];
          return (
            <Link
              key={p.project_name}
              to={`/dbt/${p.project_name}`}
              className="group flex flex-col gap-3 rounded-lg border border-border bg-card p-4 transition-colors hover:border-primary/60"
            >
              <div className="flex items-start justify-between">
                <div className="min-w-0">
                  <h3 className="truncate font-medium text-foreground group-hover:text-primary">
                    {p.project_name}
                  </h3>
                  <p className="mt-0.5 flex items-center gap-1 text-xs text-muted-foreground">
                    <Users className="h-3 w-3" /> {p.owner || "no owner"}
                  </p>
                </div>
                <div className="flex flex-col items-end gap-1">
                  <LevelBadge level={p.level} />
                  <ValidationBadge status={val?.status} errors={val?.errors} warnings={val?.warnings} />
                </div>
              </div>

              {/* manifest stats */}
              {p.counts && (
                <div className="grid grid-cols-4 gap-1.5">
                  {(
                    [
                      [Layers3, "Models", p.counts.models],
                      [Database, "Sources", p.counts.sources],
                      [Sprout, "Seeds", p.counts.seeds],
                      [ListChecks, "Tests", p.counts.tests],
                    ] as const
                  ).map(([Icon, label, n]) => (
                    <div
                      key={label}
                      className="flex flex-col items-center rounded-md border border-border/60 bg-muted/10 py-1.5"
                    >
                      <span className="flex items-center gap-1 text-sm font-semibold text-foreground">
                        <Icon className="h-3 w-3 text-muted-foreground" />
                        {n}
                      </span>
                      <span className="text-[10px] uppercase tracking-wide text-muted-foreground">{label}</span>
                    </div>
                  ))}
                </div>
              )}

              {/* feature badges */}
              <div className="flex flex-wrap gap-1">
                {Object.entries(p.features).map(([f, on]) => {
                  const meta = FEATURE_META[f];
                  const Icon = meta?.icon ?? PencilRuler;
                  return (
                    <Badge key={f} tone={on ? "success" : "neutral"} className={cn(!on && "opacity-60")}>
                      <Icon className="mr-1 h-2.5 w-2.5" />
                      {meta?.label ?? f}
                    </Badge>
                  );
                })}
              </div>

              <div className="mt-auto space-y-1 border-t border-border pt-2 text-xs text-muted-foreground">
                <div className="flex items-center justify-between">
                  <span className="flex items-center gap-1">
                    <CalendarClock className="h-3 w-3" /> Created
                  </span>
                  <span>{p.created_at ?? "—"}</span>
                </div>
                <div className="flex items-center justify-between">
                  <span className="flex items-center gap-1">
                    <GitBranch className="h-3 w-3" />
                    <span className="font-mono">{p.last_commit?.sha.slice(0, 12) ?? "no commits"}</span>
                  </span>
                  <span>{p.last_modified ?? "—"}</span>
                </div>
              </div>
            </Link>
          );
        })}
      </div>

      {!isLoading && (projects?.length ?? 0) === 0 && (
        <div className="rounded-lg border border-border bg-card p-8 text-center text-muted-foreground">
          <Database className="mx-auto h-10 w-10" />
          <p className="mt-2 text-sm">No dbt projects found. Refresh the repository or initialize a new project.</p>
        </div>
      )}
    </div>
  );
}
