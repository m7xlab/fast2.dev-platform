/**
 * ProjectDetail — one dbt project: the Overview tab (modern info
 * panel, manifest stat chips, DAG cards with cron + tag chips and
 * on/off flag indicators, recent changes) and the Configuration tab
 * (ConfigPanel), plus rename + publish actions.
 */
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  ArrowLeft,
  CalendarClock,
  CheckCircle2,
  Database,
  FileCode2,
  GitBranch,
  Layers3,
  Link2,
  ListChecks,
  Pencil,
  Play,
  RefreshCw,
  Send,
  ShieldCheck,
  Sprout,
  Tags,
  Users,
  Workflow,
  XCircle,
} from "lucide-react";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { toast } from "@/components/Toast";
import { cn } from "@/lib/utils";
import { useCapabilities } from "@/stores/auth";
import {
  useProjectChanges, useProjectSummary, useRefreshSchema, useRunProject, useValidationSummary,
} from "./api";
import {
  DAG_FLAG_LABELS, FEATURE_META, humanizeSchedule,
} from "./forms/fields";
import { ConfigPanel } from "./ConfigPanel";
import { PublishDrawer } from "./PublishDrawer";
import { RenameDialog } from "./RenameDialog";

const INFO_ICON: Record<string, typeof Database> = {
  "Project level": Layers3,
  Owner: Users,
  "Airflow DAG": Workflow,
  "Airflow DAG schedule interval": CalendarClock,
  "Airflow DAG tags": Tags,
  "Airbyte workspace ID": Link2,
  "Airbyte connection ID": Link2,
  "Data quality URL": ShieldCheck,
  "DBT Docs URL": FileCode2,
  "Repository URL": GitBranch,
};

export function ProjectDetail() {
  const { name = "" } = useParams<{ name: string }>();
  const { canEditConfigs } = useCapabilities();
  const [tab, setTab] = useState<"overview" | "config">("overview");
  const [renameOpen, setRenameOpen] = useState(false);
  const [publishOpen, setPublishOpen] = useState(false);

  const { data: summary, isLoading, refetch } = useProjectSummary(name);
  const changes = useProjectChanges(name);
  const run = useRunProject(name);
  const refreshSchema = useRefreshSchema(name);
  const validation = useValidationSummary(name);

  if (isLoading || !summary) {
    return (
      <div className="flex h-64 items-center justify-center">
        <RefreshCw className="h-5 w-5 animate-spin text-muted-foreground" />
      </div>
    );
  }

  const counts = summary.counts;

  return (
    <div className="space-y-6 p-6">
      {/* header */}
      <div className="rounded-lg border border-border bg-card px-4 py-3">
        <Link to="/dbt" className="flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
          <ArrowLeft className="h-3 w-3" /> dbt projects
        </Link>
        <div className="mt-1 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <h1 className="text-lg font-semibold text-foreground">{summary.project_name}</h1>
            <Badge tone={summary.level === "platinum" ? "warning" : summary.level === "gold" ? "success" : summary.level === "silver" ? "info" : "neutral"}>
              {summary.level || "—"}
            </Badge>
            {validation.data && (
              validation.data.status === "clean" ? (
                <Badge tone="success"><CheckCircle2 className="mr-1 h-2.5 w-2.5" />valid</Badge>
              ) : validation.data.status === "warnings" ? (
                <Badge tone="warning">{validation.data.warnings} warning{validation.data.warnings === 1 ? "" : "s"}</Badge>
              ) : (
                <Badge tone="destructive">{validation.data.errors} error{validation.data.errors === 1 ? "" : "s"}</Badge>
              )
            )}
            {summary.owner && (
              <span className="flex items-center gap-1 text-xs text-muted-foreground">
                <Users className="h-3 w-3" /> owner <span className="text-foreground">{summary.owner}</span>
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" onClick={() => setRenameOpen(true)} disabled={!canEditConfigs}>
              <Pencil className="mr-1 h-3 w-3" /> Rename
            </Button>
            <Button variant="outline" size="sm" onClick={() => setPublishOpen(true)} disabled={!canEditConfigs}>
              <Send className="mr-1 h-3 w-3" /> Publish
            </Button>
            <Button variant="outline" size="sm" onClick={() => refetch()}>
              <RefreshCw className="mr-1 h-3 w-3" /> Refresh
            </Button>
            <Button
              size="sm"
              onClick={() => run.mutate(undefined, { onSuccess: () => toast.success(`Running ${name}`) })}
              disabled={run.isPending || !canEditConfigs}
            >
              <Play className="mr-1 h-3 w-3" /> Run
            </Button>
          </div>
        </div>
        <div className="mt-3 flex items-center gap-2">
          {(["overview", "config"] as const).map((t) => (
            <button
              key={t}
              className={cn("px-3 py-1.5 text-sm", tab === t ? "border-b-2 border-primary text-foreground" : "text-muted-foreground")}
              onClick={() => setTab(t)}
            >
              {t === "overview" ? "Overview" : "Configuration"}
            </button>
          ))}
        </div>
      </div>

      {tab === "overview" ? (
        <div className="flex flex-col gap-4">
          {/* manifest stats + features */}
          <section className="rounded-lg border border-border bg-card p-4">
            <div className="flex flex-wrap items-center justify-between gap-4">
              {counts && (
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                  {(
                    [
                      [Layers3, "Models", counts.models],
                      [Database, "Sources", counts.sources],
                      [Sprout, "Seeds", counts.seeds],
                      [ListChecks, "Tests", counts.tests],
                    ] as const
                  ).map(([Icon, label, n]) => (
                    <div key={label} className="flex min-w-24 items-center gap-2 rounded-md border border-border/60 bg-muted/10 px-3 py-2">
                      <Icon className="h-4 w-4 text-muted-foreground" />
                      <div>
                        <div className="text-sm font-semibold text-foreground">{n}</div>
                        <div className="text-[10px] uppercase tracking-wide text-muted-foreground">{label}</div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
              <div className="flex flex-wrap gap-1">
                {Object.entries(summary.features).map(([f, on]) => {
                  const meta = FEATURE_META[f];
                  const Icon = meta?.icon ?? Workflow;
                  return (
                    <Badge key={f} tone={on ? "success" : "neutral"} className={cn(!on && "opacity-60")}>
                      <Icon className="mr-1 h-2.5 w-2.5" />
                      {meta?.label ?? f}
                    </Badge>
                  );
                })}
              </div>
            </div>
          </section>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            {/* modern info panel */}
            <section className="rounded-lg border border-border bg-card lg:col-span-1">
              <h2 className="border-b border-border px-4 py-2.5 text-sm font-semibold text-foreground">
                Project information
              </h2>
              <div className="flex flex-col divide-y divide-border/50">
                {summary.info.map((row) => {
                  const Icon = INFO_ICON[row.parameter] ?? FileCode2;
                  const isLink = row.link && typeof row.value === "string";
                  const internal = isLink && String(row.value).startsWith("/");
                  return (
                    <div key={row.parameter} className="flex items-center gap-3 px-4 py-2">
                      <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded bg-muted/30 text-muted-foreground">
                        <Icon className="h-3 w-3" />
                      </span>
                      <span className="w-40 shrink-0 text-xs text-muted-foreground">{row.parameter}</span>
                      <span className="min-w-0 flex-1 text-right">
                        {isLink ? (
                          internal ? (
                            <Link
                              to={String(row.value)}
                              className="inline-flex items-center gap-1 rounded-full border border-primary/30 bg-primary/10 px-2 py-0.5 font-mono text-xs text-primary hover:underline"
                            >
                              <Link2 className="h-2.5 w-2.5" />
                              Open
                            </Link>
                          ) : (
                            <a
                              href={String(row.value)}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 rounded-full border border-primary/30 bg-primary/10 px-2 py-0.5 font-mono text-xs text-primary hover:underline"
                            >
                              <Link2 className="h-2.5 w-2.5" />
                              {String(row.value).replace(/^https?:\/\//, "").slice(0, 32)}
                            </a>
                          )
                        ) : Array.isArray(row.value) ? (
                          <span className="text-xs text-foreground">{row.value.join(", ") || "—"}</span>
                        ) : (
                          <span className="font-mono text-xs text-foreground">{row.value ?? "—"}</span>
                        )}
                      </span>
                    </div>
                  );
                })}
              </div>
            </section>

            {/* DAG cards */}
            <section className="rounded-lg border border-border bg-card lg:col-span-2">
              <h2 className="border-b border-border px-4 py-2.5 text-sm font-semibold text-foreground">
                DAGs
              </h2>
              {summary.dags.length === 0 ? (
                <p className="p-4 text-xs text-muted-foreground">
                  No Airflow DAG configured yet.
                </p>
              ) : (
                <div className="flex flex-col divide-y divide-border/50">
                  {summary.dags.map((d) => (
                    <div key={d.key} className="p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <Workflow className="h-3.5 w-3.5 text-muted-foreground" />
                          <span className="font-mono text-xs text-foreground">{d.dag_id ?? d.key}</span>
                          <Badge tone="info">
                            <CalendarClock className="mr-1 h-2.5 w-2.5" />
                            {humanizeSchedule(d.schedule)}
                          </Badge>
                        </div>
                        <div className="flex items-center gap-1">
                          {Object.entries(d.flags).map(([k, v]) => {
                            const on = String(v).toLowerCase() === "true";
                            return (
                              <span
                                key={k}
                                title={`${DAG_FLAG_LABELS[k] ?? k}: ${v ?? "—"}`}
                                className={cn(
                                  "inline-flex items-center gap-1 rounded-full border px-1.5 py-0.5 text-[10px]",
                                  on
                                    ? "border-success/40 bg-success/15 text-success"
                                    : "border-border bg-muted/20 text-muted-foreground",
                                )}
                              >
                                {on ? <CheckCircle2 className="h-2.5 w-2.5" /> : <XCircle className="h-2.5 w-2.5" />}
                                {DAG_FLAG_LABELS[k] ?? k}
                              </span>
                            );
                          })}
                        </div>
                      </div>
                      <div className="mt-1.5 flex flex-wrap items-center gap-1">
                        {(d.tags ?? []).map((t) => (
                          <Badge key={t} tone="neutral"><Tags className="mr-1 h-2 w-2" />{t}</Badge>
                        ))}
                        {(d.dbt_tags ?? []).map((t) => (
                          <Badge key={t} tone="primary">dbt: {t}</Badge>
                        ))}
                        <span className="ml-1 text-xs text-muted-foreground">{d.description || ""}</span>
                      </div>
                    </div>
                  ))}
                </div>
              )}
              <div className="border-t border-border px-4 py-2.5">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() =>
                    refreshSchema.mutate(undefined, {
                      onSuccess: (res) => {
                        if (res.up_to_date) {
                          toast.success("Schema is up to date: every Airbyte stream is already in this project");
                        } else {
                          toast.success(`New Airbyte streams added on branch ${String(res.branch_name ?? "")}`);
                        }
                      },
                      onError: (err: Error) => toast.error(`Schema refresh failed: ${err.message}`),
                    })
                  }
                  disabled={refreshSchema.isPending}
                >
                  <RefreshCw className="mr-1 h-3 w-3" /> Refresh schema
                </Button>
              </div>
            </section>

            {/* recent changes */}
            <section className="rounded-lg border border-border bg-card lg:col-span-3">
              <h2 className="border-b border-border px-4 py-2.5 text-sm font-semibold text-foreground">
                Recent changes
              </h2>
              {(changes.data?.changes.length ?? 0) === 0 ? (
                <p className="p-4 text-xs text-muted-foreground">No recorded changes for this project.</p>
              ) : (
                <ul className="flex flex-col gap-1 p-3 text-xs">
                  {(changes.data?.changes ?? []).map((c, i) => (
                    <li key={i} className="flex items-center gap-2 rounded border border-border/50 px-2 py-1">
                      <span className="font-mono text-muted-foreground">{c.at ?? "—"}</span>
                      <Badge tone={c.status_code < 400 ? "success" : "destructive"}>{c.status_code}</Badge>
                      <span className="text-foreground">{c.method}</span>
                      <span className="font-mono text-muted-foreground">{c.path}</span>
                      <span className="ml-auto text-muted-foreground">{c.actor || "system"}</span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        </div>
      ) : (
        <ConfigPanel project={name} files={summary.files} />
      )}

      <RenameDialog open={renameOpen} onClose={() => setRenameOpen(false)} project={name} />
      <PublishDrawer project={name} open={publishOpen} onClose={() => setPublishOpen(false)} />
    </div>
  );
}
