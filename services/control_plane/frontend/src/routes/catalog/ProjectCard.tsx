import { useEffect, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import {
  Play, ExternalLink, AlertTriangle, CheckCircle2, Loader2, Database, Power,
  Trash2,
} from "lucide-react";
import { Card } from "@/components/Card";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/Dialog";
import { toast } from "@/components/Toast";
import { api } from "@/lib/api";
import { cn, formatBytes, formatDateRelative } from "@/lib/utils";
import { useCapabilities } from "@/stores/auth";
import { ErdSwitch } from "./ErdSwitch";
import {
  type RegenStatus,
  isRegenRunning,
  regenLiveState,
} from "@/routes/catalog/regenStatus";

export interface CatalogProject {
  name: string;
  path: string;
  last_build_at: string | null;
  last_status: "success" | "error" | "running" | "never" | "idle" | string;
  last_error?: string | null;
  enabled: boolean;
  /** Trigger of the newest build ("ci" / "manual" / …). */
  last_build_trigger?: string | null;
  model_count: number;
  column_count: number;
  has_erd: boolean;
  erd_enabled?: boolean;
  last_built_size_bytes: number;
}

interface Props {
  project: CatalogProject;
}

const STATUS_TONE: Record<string, "success" | "destructive" | "info" | "neutral"> = {
  success: "success",
  error: "destructive",
  running: "info",
  never: "neutral",
  idle: "neutral",
};

const STATUS_LABEL: Record<string, string> = {
  success: "ok",
  error: "error",
  running: "running",
  never: "never",
  idle: "idle",
};

const STATUS_BORDER: Record<string, string> = {
  success: "border-l-success",
  error: "border-l-destructive",
  running: "border-l-info",
  never: "border-l-muted",
  idle: "border-l-muted",
};

/**
 * One project in the /f2dc picker grid.
 *
 * Actions mirror the f2dq project card (same product family):
 * "Run now" fires POST /api/f2dc/projects/{name}/regenerate (Administrators
 * and Users — require_can_run server-side; the backend blocks the HTTP
 * request until the runner finishes, so the mutation is allowed to take
 * its time), the footer shows the last run on its own line (with its
 * trigger source — no schedule; f2dc refreshes on every CI sync), and
 * Remove un-enrolls the project via
 * DELETE /api/f2dc/projects/{name} behind a confirm dialog (Administrators
 * only — require_admin). We show "Queued…" immediately on click and fire
 * a toast.
 *
 * While the mutation is in flight we poll
 * /api/f2dc/projects/{name}/regen-status every 2s to surface live
 * status changes. While the run is queued or in flight the card is
 * locked exactly like the f2dq card: "Open" and "Run now" are replaced
 * by the "Generating fresh data… / Queued…" badge and Remove renders
 * disabled, so a half-built catalog can't be opened. The lock clears
 * itself when /regen-status settles on success/error. The "Open" link
 * routes to the per-project detail page (which mounts the catalog SPA).
 * The legacy ``/data-catalog`` route remains a working alias.
 */
export function ProjectCard({ project }: Props) {
  const qc = useQueryClient();
  // RBAC capability matrix (Administrators / Users / Viewers) — the
  // backend re-checks every one of these gates server-side
  // (require_can_run / require_admin); this only controls visibility.
  // Run-lock still composes on top: while busy, Open/Run vanish and
  // Remove is disabled regardless of role.
  const { canRun, canRemove, canEditSchedule } = useCapabilities();

  const regen = useMutation({
    mutationFn: () =>
      api.post<{ state: string }>(
        `/api/f2dc/projects/${encodeURIComponent(project.name)}/regenerate`,
      ),
    onSuccess: () => {
      toast.success(`Regeneration triggered for ${project.name}`);
      qc.invalidateQueries({ queryKey: ["catalog-projects"] });
      qc.invalidateQueries({
        queryKey: ["catalog-project-status", project.name],
      });
    },
    onError: (err: Error) => {
      toast.error(err?.message || `Failed to trigger regen for ${project.name}`);
      qc.invalidateQueries({
        queryKey: ["catalog-project-status", project.name],
      });
    },
  });

  // Unenroll: deletes the f2dc registry row, the dbt project directory
  // under /data/projects and the generated reports by default, so the
  // next filesystem scan cannot re-register it. Mirrors the
  // f2dq card's Remove (confirm-before-destructive + trash button) but uses
  // the shared styled <Dialog> instead of a native window.confirm so the
  // prompt matches the rest of the console.
  const [confirmOpen, setConfirmOpen] = useState(false);
  const unenroll = useMutation({
    mutationFn: () =>
      api.del<{ name: string; unenrolled: boolean }>(
        `/api/f2dc/projects/${encodeURIComponent(project.name)}?purge_reports=true`,
      ),
    onSuccess: () => {
      toast.success(
        `Removed ${project.name} from Data Catalog (project directory deleted)`,
      );
      qc.invalidateQueries({ queryKey: ["catalog-projects"] });
    },
    onError: (err: Error) => {
      toast.error(err?.message || `Failed to remove ${project.name}`);
    },
  });

  // Only hit regen-status while a run is actually in flight — same gating
  // as the f2dq card. Idle projects serve last_status from the cheap list
  // payload; an in-flight run (mutation pending, or last_status="running"
  // after a reload) polls every 2s until the runner flips to success/error.
  const status = useQuery({
    queryKey: ["catalog-project-status", project.name],
    queryFn: () =>
      api.get<RegenStatus>(
        `/api/f2dc/projects/${encodeURIComponent(project.name)}/regen-status`,
      ),
    enabled: regen.isPending || project.last_status === "running",
    refetchInterval: (q) => {
      if (regen.isPending) return 2000;
      if (isRegenRunning(q.state.data, project.last_status)) return 2000;
      return false;
    },
    refetchIntervalInBackground: false,
  });

  useEffect(() => {
    const s = status.data?.state;
    if ((s === "success" || s === "error") && regen.isPending) {
      qc.invalidateQueries({ queryKey: ["catalog-projects"] });
    }
  }, [status.data?.state, regen.isPending, qc]);

  const liveStatus = regenLiveState(status.data, project.last_status);
  // ``generating`` = the runner is actually mid-build; ``busy`` = generating
  // OR the regenerate request is still in flight (queued). While busy the
  // card is LOCKED the same way the f2dq card locks: Open and Run now are
  // replaced by the in-progress badge and Remove is rendered disabled, so a
  // half-written build can never be opened and no second run can be fired.
  const generating = isRegenRunning(status.data, project.last_status);
  const busy = generating || regen.isPending;
  const runDisabled =
    !canRun || regen.isPending || unenroll.isPending || generating;
  const liveRunAt =
    status.data?.started_at && generating
      ? status.data.started_at
      : project.last_build_at;

  const tone = STATUS_TONE[liveStatus] ?? "neutral";
  const label = STATUS_LABEL[liveStatus] ?? liveStatus;
  const border = STATUS_BORDER[liveStatus] ?? "border-l-muted";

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
            <h3 className="truncate text-base font-semibold tracking-tight">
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
        <Badge tone={tone} className="shrink-0">
          {liveStatus === "running" && (
            <Loader2 className="mr-1 h-3 w-3 animate-spin" />
          )}
          {liveStatus === "success" && (
            <CheckCircle2 className="mr-1 h-3 w-3" />
          )}
          {liveStatus === "error" && (
            <AlertTriangle className="mr-1 h-3 w-3" />
          )}
          {label}
        </Badge>
      </header>

      <dl className="grid grid-cols-4 gap-3 rounded-md border border-border bg-background/40 p-3 text-xs">
        <div>
          <dt className="text-muted-foreground">Models</dt>
          <dd className="mt-0.5 font-mono text-base tabular-nums">
            {project.model_count ?? 0}
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Columns</dt>
          <dd className="mt-0.5 font-mono text-base tabular-nums">
            {project.column_count ?? 0}
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Site</dt>
          <dd className="mt-0.5 font-mono text-base tabular-nums">
            {project.last_built_size_bytes > 0
              ? formatBytes(project.last_built_size_bytes)
              : "—"}
          </dd>
        </div>
        <div>
          <dt
            className="text-muted-foreground"
            title={
              project.erd_enabled !== false && !project.has_erd
                ? "On, but no relationships are declared in this project"
                : "Entity-relationship diagram"
            }
          >
            ERD
          </dt>
          <dd className="mt-1.5 text-base">
            <ErdSwitch
              name={project.name}
              enabled={project.erd_enabled !== false}
              editable={canEditSchedule}
              disabled={busy}
            />
          </dd>
        </div>
      </dl>

      <footer className="mt-auto space-y-2 pt-1">
        {/* Last-run line — owns a full card row so the text is never
            squeezed to ~110px (and truncated) by the action buttons
            beside it. Long content wraps instead of clipping. No schedule
            here — f2dc refreshes on every CI sync + manual "Run now". */}
        <div
          className="flex flex-wrap items-center gap-x-1.5 text-xs leading-4 text-muted-foreground"
          data-testid="f2dc-run-line"
        >
          <span>
            last run {formatDateRelative(liveRunAt)}
            {project.last_build_trigger ? ` (${project.last_build_trigger})` : ""}
          </span>
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
          {busy ? (
            /* Locked while a run is queued/in flight — mirrors the f2dq
               card: a single in-progress badge stands in for Open/Run and
               the trash button stays visible but disabled. The badge polls
               /regen-status every 2s and the whole lock clears on its own
               when the runner flips to success/error. */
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
                  onClick={() => setConfirmOpen(true)}
                  disabled
                  title="Remove from Data Catalog (unavailable while generating)"
                  aria-label={`Remove ${project.name} from Data Catalog`}
                  className="text-muted-foreground"
                  data-testid="f2dc-unenroll"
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
                  title="Run catalog regeneration now (Administrators and Users)"
                >
                  <Play className="mr-1.5 h-3.5 w-3.5" />
                  Run now
                </Button>
              )}
              <Button
                asChild
                size="sm"
                variant="ghost"
                title="Open project detail"
              >
                <Link to={`/f2dc/${encodeURIComponent(project.name)}`}>
                  Open
                  <ExternalLink className="ml-1.5 h-3.5 w-3.5" />
                </Link>
              </Button>
              {canRemove && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setConfirmOpen(true)}
                  disabled={unenroll.isPending}
                  title="Remove from Data Catalog (unenroll)"
                  aria-label={`Remove ${project.name} from Data Catalog`}
                  className="text-muted-foreground hover:text-destructive"
                  data-testid="f2dc-unenroll"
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

      {/* Styled destructive confirmation — replaces the old native
          window.confirm (which rendered as an unstyled "data.fast2.dev
          says" browser dialog). Same shared <Dialog> primitives the
          console uses everywhere else. */}
      <Dialog open={confirmOpen} onOpenChange={setConfirmOpen}>
        <DialogContent className="max-w-md" data-testid="f2dc-remove-dialog">
          <DialogHeader>
            <DialogTitle>
              Remove “{project.name}” from Data Catalog?
            </DialogTitle>
            <DialogDescription>
              This removes the catalog entry, the generated site and
              reports, and the dbt project source under{" "}
              <code className="font-mono text-xs">
                /data/projects/{project.name}
              </code>
              .
            </DialogDescription>
          </DialogHeader>
          <p className="text-xs text-muted-foreground">
            The next CI sync re-materialises it from its repository.
          </p>
          <DialogFooter>
            <Button
              size="sm"
              variant="outline"
              onClick={() => setConfirmOpen(false)}
            >
              Cancel
            </Button>
            <Button
              size="sm"
              variant="destructive"
              onClick={() => {
                setConfirmOpen(false);
                unenroll.mutate();
              }}
              disabled={unenroll.isPending}
              data-testid="f2dc-remove-confirm"
            >
              Remove
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  );
}