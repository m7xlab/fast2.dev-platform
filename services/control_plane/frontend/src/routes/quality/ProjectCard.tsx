import { useEffect, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  Play, ExternalLink, AlertTriangle, CheckCircle2, Loader2,
  Database, Power, X, Terminal, Trash2, Hourglass,
} from "lucide-react";
import { Card } from "@/components/Card";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { toast } from "@/components/Toast";
import { api } from "@/lib/api";
import { cn, formatDateRelative } from "@/lib/utils";
import { useCapabilities } from "@/stores/auth";
import {
  type RegenStatus,
  isRegenRunning,
  regenLiveState,
} from "@/routes/quality/regenStatus";

export interface QualityProject {
  name: string;
  path: string;
  last_run_at: string | null;
  last_status: "success" | "error" | "running" | "never" | string;
  last_error?: string | null;
  waiting_for_data?: boolean;
  status_message?: string | null;
  enabled: boolean;
  cron: string;
  /** Schedule switch — ``false`` means no cron: manual "Run now" only. */
  schedule_enabled?: boolean;
  alert_count: number;
  schema_drift_count: number;
  test_count: number;
}

interface Props {
  project: QualityProject;
}

const STATUS_TONE: Record<string, "success" | "destructive" | "info" | "neutral"> = {
  success: "success",
  error: "destructive",
  running: "info",
  never: "neutral",
  waiting_for_data: "info",
};

const STATUS_LABEL: Record<string, string> = {
  success: "ok",
  error: "error",
  running: "running",
  never: "never",
  waiting_for_data: "No data yet",
};

const STATUS_BORDER: Record<string, string> = {
  success: "border-l-success",
  error: "border-l-destructive",
  running: "border-l-info",
  never: "border-l-muted",
  waiting_for_data: "border-l-info",
};

/**
 * One project in the /f2dq picker grid.
 *
 * "Run now" fires POST /api/f2dq/projects/{name}/regenerate. The
 * backend blocks the HTTP request until the runner finishes, so the
 * mutation timeout is set to 5 min. We show "Queued…" immediately on
 * click and fire a toast.
 *
 * While the mutation is in flight we poll
 * /api/f2dq/projects/{name}/regen-status every 2s to surface live
 * status changes. The "Open" link routes to the per-project detail
 * page (overview / schema drift / anomalies /
 * table samples panels). The legacy ``/data-quality`` route remains a
 * working alias.
 */
export function ProjectCard({ project }: Props) {
  const qc = useQueryClient();
  // RBAC capability matrix (Administrators / Users / Viewers) — the
  // backend re-checks every one of these gates server-side
  // (require_can_run / require_admin); this only controls visibility.
  // Run-lock still composes on top: while busy, Open/Run vanish and
  // Remove is disabled regardless of role.
  const { canRun, canRemove } = useCapabilities();
  // ``errorDialogOpen`` controls the modal that shows the last-run
  // error stack. The badge itself is a button when there is an
  // error to show, a plain badge otherwise. The dialog uses the
  // native ``<dialog>`` element which the browser closes on Esc
  // and backdrop click for free — no Radix Dialog needed.
  const [errorDialogOpen, setErrorDialogOpen] = useState(false);

  const regen = useMutation({
    mutationFn: () =>
      api.post<{ status: string }>(
        `/api/f2dq/projects/${encodeURIComponent(project.name)}/regenerate`,
      ),
    onSuccess: () => {
      toast.success(`Regeneration triggered for ${project.name}`);
      qc.invalidateQueries({ queryKey: ["quality-projects"] });
      qc.invalidateQueries({
        queryKey: ["quality-project-status", project.name],
      });
    },
    onError: (err: Error) => {
      toast.error(err?.message || `Failed to trigger regen for ${project.name}`);
      qc.invalidateQueries({
        queryKey: ["quality-project-status", project.name],
      });
    },
  });

  // Unenroll: deletes the f2dq registry row, the dbt project directory
  // under /data/projects (+ reports by default) so the next sync cannot
  // re-enroll it. A later CI sync re-materialises the project from its
  // repository — it stays off /f2dq unless DATA_QUALITY is truthy.
  const unenroll = useMutation({
    mutationFn: () =>
      api.del<{ name: string; unenrolled: boolean }>(
        `/api/f2dq/projects/${encodeURIComponent(project.name)}?purge_reports=true`,
      ),
    onSuccess: () => {
      toast.success(
        `Removed ${project.name} from Data Quality (project directory deleted)`,
      );
      qc.invalidateQueries({ queryKey: ["quality-projects"] });
    },
    onError: (err: Error) => {
      toast.error(err?.message || `Failed to remove ${project.name}`);
    },
  });

  const confirmUnenroll = () => {
    const ok = window.confirm(
      `Remove “${project.name}” from Data Quality?\n\n` +
        "This deletes the Quality registry entry, the generated reports " +
        "and the dbt project under /data/projects.\n\n" +
        "The next CI sync re-materialises it from its repository; it stays " +
        "off the list unless DATA_QUALITY is still True.",
    );
    if (ok) unenroll.mutate();
  };

  // Only hit regen-status while a run is actually in flight. A
  // default-enabled query here used to fire once per ProjectCard on
  // every /f2dq visit (and keep the SPA chatty even on Home if the
  // picker ever mounted in the shell). Idle projects serve
  // last_status from the cheap list payload.
  const status = useQuery({
    queryKey: ["quality-project-status", project.name],
    queryFn: () =>
      api.get<RegenStatus>(
        `/api/f2dq/projects/${encodeURIComponent(project.name)}/regen-status`,
      ),
    enabled: regen.isPending || project.last_status === "running",
    refetchInterval: (q) => {
      if (regen.isPending) return 2000;
      if (isRegenRunning(q.state.data)) return 2000;
      return false;
    },
    refetchIntervalInBackground: false,
  });

  useEffect(() => {
    const s = regenLiveState(status.data);
    if ((s === "success" || s === "error" || s === "waiting_for_data") && regen.isPending) {
      qc.invalidateQueries({ queryKey: ["quality-projects"] });
    }
  }, [status.data, regen.isPending, qc]);

  const liveStatus = regenLiveState(status.data, project.last_status);
  const generating = isRegenRunning(status.data, project.last_status);
  const liveRunAt =
    status.data?.started_at && generating
      ? status.data.started_at
      : project.last_run_at;

  // Prefer the most recent error from the live regen-status query
  // (which the runner fills in immediately) over the stale
  // ``project.last_error`` snapshot. This is what the dialog
  // shows when the user clicks the error badge.
  const liveError =
    liveStatus === "error" && status.data?.error
      ? status.data.error
      : project.last_error;

  const waitingMessage =
    liveStatus === "waiting_for_data"
      ? status.data?.error || project.status_message || project.last_error
      : null;

  const tone = STATUS_TONE[liveStatus] ?? "neutral";
  const label = STATUS_LABEL[liveStatus] ?? liveStatus;
  const border = STATUS_BORDER[liveStatus] ?? "border-l-muted";

  // The "Open" button routes into the F2DQ detail page (and from
  // there into the F2DQ SPA). The detail page renders the
  // OverviewPanel / SchemaDriftPanel etc. — all of which depend on
  // the JSON artefacts on disk. A project that has never been
  // compiled, or whose last run failed, has no artefacts and the
  // detail page would render empty shells.
  //
  // Rule: "Open" is enabled **only** when the last run status is
  // ``success``. While generating (``running``), Open/Run are
  // replaced by a single footer badge so users cannot open a
  // half-built view. After a failure (``error``) or never-run,
  // the user must hit "Run now" first.
  const busy = generating || regen.isPending;
  const canOpen =
    (liveStatus === "success" || liveStatus === "waiting_for_data") && !busy;
  const openTitle = canOpen
    ? "Open project detail"
    : liveStatus === "error"
      ? "Last run failed — click Run now to retry, then Open"
      : "No successful run yet — click Run now to compile + generate, then Open";
  const runDisabled = !canRun || regen.isPending || unenroll.isPending || generating;

  return (
    <Card
      className={cn(
        "group flex flex-col gap-4 border-l-4 p-5 transition-shadow hover:shadow-md focus-within:ring-2 focus-within:ring-ring",
        border,
      )}
      tabIndex={0}
      aria-label={`Project ${project.name}, status ${label}`}
    >
      <header className="flex items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <Database className="h-4 w-4 shrink-0 text-muted-foreground" />
            <h3 className="line-clamp-2 [overflow-wrap:anywhere] text-base font-semibold tracking-tight" title={project.name}>
              {project.name}
            </h3>
            {project.enabled === false && (
              <Badge tone="neutral" className="shrink-0">
                <Power className="mr-1 h-3 w-3" />
                disabled
              </Badge>
            )}
          </div>
          <p
            className="mt-1 truncate font-mono text-xs text-muted-foreground"
            title={project.path}
          >
            {project.path}
          </p>
        </div>
        {liveStatus === "error" && liveError ? (
          // The error badge is a real <button> when there is an
          // error to show. Clicking opens a modal with the full
          // error stack. The badge itself still looks like a
          // status pill (it carries the destructive tone) but
          // gets a hover ring + cursor-pointer so it feels
          // clickable.
          <button
            type="button"
            onClick={() => setErrorDialogOpen(true)}
            className={cn(
              "inline-flex shrink-0 cursor-pointer items-center gap-1 rounded-full border px-2 py-0.5 text-xs font-medium",
              "bg-destructive/15 text-destructive border-destructive/30",
              "transition-colors hover:bg-destructive/25 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-destructive/40",
            )}
            title="Click to see the full error"
            aria-label={`Project ${project.name} failed: ${liveError.slice(0, 80)}…`}
          >
            <AlertTriangle className="h-3 w-3" />
            {label}
          </button>
        ) : (
          <Badge tone={tone} className="shrink-0" title={waitingMessage ?? undefined}>
            {liveStatus === "running" && (
              <Loader2 className="mr-1 h-3 w-3 animate-spin" />
            )}
            {liveStatus === "success" && (
              <CheckCircle2 className="mr-1 h-3 w-3" />
            )}
            {liveStatus === "waiting_for_data" && (
              <Hourglass className="mr-1 h-3 w-3" />
            )}
            {label}
          </Badge>
        )}
      </header>


      <dl className="grid grid-cols-3 gap-3 rounded-md border border-border bg-background/40 p-3 text-xs">
        <div>
          <dt className="text-muted-foreground">Alerts</dt>
          <dd className="mt-0.5 font-mono text-base tabular-nums">
            {project.alert_count ?? 0}
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Drift</dt>
          <dd className="mt-0.5 font-mono text-base tabular-nums">
            {project.schema_drift_count ?? 0}
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Tests</dt>
          <dd className="mt-0.5 font-mono text-base tabular-nums">
            {project.test_count ?? 0}
          </dd>
        </div>
      </dl>

      <footer className="mt-auto space-y-2 pt-1">
        {/* Schedule line — owns a full card row so the cron + last-run
            text is never squeezed to ~110px (and truncated) by the
            action buttons beside it. Long content wraps instead of
            clipping; a disabled schedule says so explicitly. */}
        <div
          className="flex flex-wrap items-center gap-x-1.5 text-xs leading-4 text-muted-foreground"
          data-testid="f2dq-schedule-line"
        >
          {project.schedule_enabled === false ? (
            <span
              className="font-medium"
              title="Schedule disabled — this project only regenerates via Run now"
            >
              schedule disabled · manual only
            </span>
          ) : (
            <>
              <span className="font-mono">{project.cron || "—"}</span>
              <span aria-hidden>·</span>
              <span>last run {formatDateRelative(liveRunAt)}</span>
            </>
          )}
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
          {busy ? (
            <>
              <Badge
                tone="info"
                className="shrink-0"
                title="Generation in progress — Open unlocks when finished"
                aria-live="polite"
              >
                <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                {generating ? "Generating fresh data…" : "Queued…"}
              </Badge>
              {canRemove && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={confirmUnenroll}
                  disabled
                  title="Remove from Data Quality (unavailable while generating)"
                  aria-label={`Remove ${project.name} from Data Quality`}
                  className="text-muted-foreground"
                  data-testid="f2dq-unenroll"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </Button>
              )}
            </>
          ) : (
            <>
              {canRun && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => regen.mutate()}
                  disabled={runDisabled}
                  title="Run quality overview now (Administrators and Users)"
                >
                  <Play className="mr-1.5 h-3.5 w-3.5" />
                  Run now
                </Button>
              )}
              <Button
                asChild={canOpen}
                size="sm"
                variant="ghost"
                disabled={!canOpen || unenroll.isPending}
                title={openTitle}
                aria-label={openTitle}
              >
                {canOpen ? (
                  <Link to={`/f2dq/${encodeURIComponent(project.name)}`}>
                    Open
                    <ExternalLink className="ml-1.5 h-3.5 w-3.5" />
                  </Link>
                ) : (
                  <span className="inline-flex cursor-not-allowed items-center opacity-50">
                    Open
                    <ExternalLink className="ml-1.5 h-3.5 w-3.5" />
                  </span>
                )}
              </Button>
              {canRemove && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={confirmUnenroll}
                  disabled={unenroll.isPending}
                  title="Remove from Data Quality (unenroll)"
                  aria-label={`Remove ${project.name} from Data Quality`}
                  className="text-muted-foreground hover:text-destructive"
                  data-testid="f2dq-unenroll"
                >
                  {unenroll.isPending ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Trash2 className="h-3.5 w-3.5" />
                  )}
                </Button>
              )}
            </>
          )}
        </div>
      </footer>

      {/* Error dialog — opens when the user clicks the error
          badge. Shows the full error stack in a monospaced,
          scrollable <pre> so a multi-line traceback is readable.
          The native <dialog> element is closed by Esc and by a
          backdrop click; we also expose an explicit close button
          in the top-right. */}
      {errorDialogOpen && liveError && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby={`${project.name}-error-title`}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
          onClick={(e) => {
            if (e.target === e.currentTarget) setErrorDialogOpen(false);
          }}
        >
          <div className="flex max-h-[80vh] w-full max-w-3xl flex-col overflow-hidden rounded-lg border border-border bg-card text-card-foreground shadow-2xl">
            <header className="flex items-center justify-between gap-3 border-b border-border bg-destructive/10 px-5 py-3">
              <div className="flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 text-destructive" />
                <h2
                  id={`${project.name}-error-title`}
                  className="text-sm font-semibold text-destructive"
                >
                  Last run failed — {project.name}
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setErrorDialogOpen(false)}
                className="rounded-md p-1 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                aria-label="Close error dialog"
              >
                <X className="h-4 w-4" />
              </button>
            </header>
            <div className="flex items-center gap-2 border-b border-border bg-muted/40 px-5 py-2 text-xs text-muted-foreground">
              <Terminal className="h-3.5 w-3.5" />
              <span>stderr from the dbt / f2dq runner</span>
              <span className="ml-auto font-mono">
                {formatDateRelative(liveRunAt)}
              </span>
            </div>
            <pre
              className="flex-1 overflow-auto whitespace-pre-wrap break-words bg-background/60 px-5 py-4 font-mono text-xs leading-relaxed text-foreground"
              data-testid="f2dq-error-stack"
            >
              {liveError}
            </pre>
            <footer className="flex items-center justify-end gap-2 border-t border-border bg-muted/40 px-5 py-3">
              <Button
                size="sm"
                variant="outline"
                onClick={() => setErrorDialogOpen(false)}
              >
                Close
              </Button>
              {canRun && (
                <Button
                  size="sm"
                  onClick={() => {
                    setErrorDialogOpen(false);
                    regen.mutate();
                  }}
                  disabled={runDisabled}
                >
                  {regen.isPending || generating ? (
                    <>
                      <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                      Queued…
                    </>
                  ) : (
                    <>
                      <Play className="mr-1.5 h-3.5 w-3.5" />
                      Run again
                    </>
                  )}
                </Button>
              )}
            </footer>
          </div>
        </div>
      )}
    </Card>
  );
}
