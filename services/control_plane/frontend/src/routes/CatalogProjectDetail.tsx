import { useParams, Link, useLocation } from "react-router-dom";
import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  Loader2,
  AlertTriangle,
  Database,
  Clock,
  CheckCircle2,
  FileSearch,
  Play,
  RefreshCw,
  ExternalLink,
} from "lucide-react";
import { Card } from "@/components/Card";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { api } from "@/lib/api";
import { toast } from "@/components/Toast";
import { formatBytes, formatDateRelative, formatDateShort } from "@/lib/utils";
import { useCapabilities } from "@/stores/auth";
import {
  type RegenStatus,
  isRegenRunning,
  regenLiveState,
} from "@/routes/catalog/regenStatus";
import { CatalogSpa } from "./catalog/spa/CatalogSpa";

interface CatalogProjectFull {
  name: string;
  path: string;
  enabled: boolean;
  last_build_at: string | null;
  last_status: string;
  last_error?: string | null;
  model_count: number;
  column_count: number;
  has_erd: boolean;
  last_built_size_bytes: number;
  last_build_trigger?: string | null;
  last_ci_build_at?: string | null;
  has_site?: boolean;
  site_dir?: string;
}

/**
 * Detail page for /f2dc/:name (alias /data-catalog/:name).
 *
 * Renders the project meta + the vendored upstream `dbdocs` catalog SPA
 * (`routes/catalog/spa/CatalogSpa` mounts `public/f2dc-spa/` verbatim), which
 * fetches the external gzip data payload (`/api/f2dc/projects/{name}/data.gz`).
 * No iframes anywhere. The /:name/view sub-route also mounts this component
 * in focus mode (the SPA fills the viewport).
 *
 * The Run now button posts /regenerate; while the run is queued or in
 * flight the catalog body is replaced by the f2dq-style generating
 * overlay (Run / Open viewer disabled) and /regen-status is polled every
 * 2s until the runner settles — the lock then clears on its own.
 */
export function CatalogProjectDetail() {
  const { name = "" } = useParams<{ name: string }>();
  const location = useLocation();
  const qc = useQueryClient();
  const focusView = location.pathname.endsWith("/view");
  // Hooks must stay above the early returns below: React error #310
  // ("rendered more hooks than during the previous render") fires when
  // this is declared after them, because the loading render returns
  // early with one fewer hook than the resolved render.
  const [viewerKey, setViewerKey] = useState(0);
  // RBAC — "Run now" is a run capability (Administrators + Users);
  // Viewers get the read-only page. Declared with the other hooks so the
  // hook count never depends on the early returns below (React #310).
  const { canRun } = useCapabilities();

  const regen = useMutation({
    mutationFn: () =>
      api.post<{ state: string }>(
        `/api/f2dc/projects/${encodeURIComponent(name)}/regenerate`,
        {},
      ),
    onSuccess: () => {
      toast.success(`Regeneration triggered for ${name}`);
      qc.invalidateQueries({ queryKey: ["catalog-projects"] });
      qc.invalidateQueries({ queryKey: ["catalog-project", name] });
      qc.invalidateQueries({ queryKey: ["catalog-project-status", name] });
    },
    onError: (err: Error) => {
      toast.error(err?.message || `Failed to trigger regen for ${name}`);
    },
  });

  const project = useQuery({
    queryKey: ["catalog-project", name],
    queryFn: () =>
      api.get<CatalogProjectFull>(
        `/api/f2dc/projects/${encodeURIComponent(name)}`,
      ),
    enabled: Boolean(name),
    // Keep project meta fresh while generating so last_status flips off
    // "running" after unlock (same as the f2dq detail page).
    refetchInterval: (q) =>
      q.state.data?.last_status === "running" || regen.isPending ? 2000 : false,
  });

  // Always fetch regen-status on mount / deep link so an in-flight run
  // (last_status="running" from the DB) immediately drives the generating
  // overlay — never a browsable half-built catalog. Keep polling while
  // running or while the manual trigger is pending; stop on success/error
  // (mirrors QualityProjectDetail). NOTE: the runner's canonical field is
  // ``state`` — the old ``status`` read here always fell back to the DB.
  const status = useQuery({
    queryKey: ["catalog-project-status", name],
    queryFn: () =>
      api.get<RegenStatus>(
        `/api/f2dc/projects/${encodeURIComponent(name)}/regen-status`,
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
          <Link to="/f2dc">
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
  // Locked while queued (manual trigger in flight) or running — same rule
  // as the card and the f2dq detail page: the overlay owns the screen and
  // Run / Open viewer stay disabled until /regen-status settles.
  const busy = generating || regen.isPending;

  const tone =
    s === "success"
      ? "success"
      : s === "error"
      ? "destructive"
      : s === "running"
      ? "info"
      : "neutral";

  return (
    <div className="flex h-full flex-col space-y-6 p-6">
      <div className="flex items-center justify-between gap-3">
        <Button asChild variant="ghost" size="sm">
          <Link to="/f2dc">
            <ArrowLeft className="mr-1.5 h-3.5 w-3.5" />
            Back to projects
          </Link>
        </Button>
        <div className="flex items-center gap-2">
          <Badge tone={tone}>
            {generating && <Loader2 className="mr-1 h-3 w-3 animate-spin" />}
            {s}
          </Badge>
          {canRun && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => regen.mutate()}
              disabled={regen.isPending || generating}
              title="Run the catalog regeneration now (Administrators + Users)"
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
          <Button
            asChild={!busy}
            size="sm"
            variant="ghost"
            disabled={busy}
            title={
              busy
                ? "Locked while generation is in progress"
                : "Open the full-screen catalog viewer"
            }
          >
            {busy ? (
              <span className="inline-flex cursor-not-allowed items-center opacity-50">
                <ExternalLink className="mr-1.5 h-3.5 w-3.5" />
                Open viewer
              </span>
            ) : (
              <Link to={`/f2dc/${encodeURIComponent(name)}/view`}>
                <ExternalLink className="mr-1.5 h-3.5 w-3.5" />
                Open viewer
              </Link>
            )}
          </Button>
        </div>
      </div>

      <header className="space-y-1">
        <div className="flex items-center gap-2">
          <Database className="h-5 w-5 text-primary" />
          <h1 className="text-xl font-semibold tracking-tight">{p.name}</h1>
        </div>
        <p className="font-mono text-xs text-muted-foreground">{p.path}</p>
      </header>

      {busy ? (
        /* Locked while a run is queued or in flight — the same
           in-progress overlay the f2dq detail page shows. Deep-linking
           /f2dc/:name during a build gets the overlay, never a
           browsable half-written catalog. */
        <GeneratingOverlay
          startedAt={status.data?.started_at || p.last_build_at}
        />
      ) : (
        <>
          {!focusView && (
            <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
              <Card className="p-4">
                <div className="flex items-center gap-2 text-xs uppercase tracking-wide text-muted-foreground">
                  <Clock className="h-3.5 w-3.5" />
                  Last build
                </div>
                <p className="mt-2 text-sm">
                  {formatDateRelative(p.last_build_at)}
                </p>
                {p.last_build_at && (
                  <p className="font-mono text-xs text-muted-foreground">
                    {formatDateShort(p.last_build_at)}
                  </p>
                )}
              </Card>
              <Card className="p-4">
                <div className="flex items-center gap-2 text-xs uppercase tracking-wide text-muted-foreground">
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  Counts
                </div>
                <dl className="mt-2 grid grid-cols-3 gap-2 text-xs">
                  <div>
                    <dt className="text-muted-foreground">Models</dt>
                    <dd className="font-mono text-base tabular-nums">
                      {p.model_count ?? 0}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">Columns</dt>
                    <dd className="font-mono text-base tabular-nums">
                      {p.column_count ?? 0}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">ERD</dt>
                    <dd className="font-mono text-base">
                      {p.has_erd ? "yes" : "no"}
                    </dd>
                  </div>
                </dl>
              </Card>
              <Card className="p-4">
                <div className="flex items-center gap-2 text-xs uppercase tracking-wide text-muted-foreground">
                  <FileSearch className="h-3.5 w-3.5" />
                  Site
                </div>
                <p className="mt-2 text-sm">
                  {p.last_built_size_bytes > 0
                    ? formatBytes(p.last_built_size_bytes)
                    : "—"}
                </p>
              </Card>
            </div>
          )}

          {p.has_site ? (
            <Card className="flex min-h-0 flex-1 flex-col overflow-hidden p-0">
              <div className="flex items-center justify-between border-b border-border bg-card/40 px-4 py-2 text-xs text-muted-foreground">
                <div className="flex items-center gap-2">
                  <Database className="h-3.5 w-3.5" />
                  <span>Catalog viewer</span>
                </div>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setViewerKey((k) => k + 1)}
                >
                  <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
                  Reload
                </Button>
              </div>
              {/* The native f2dc React SPA — no iframe. Re-key on build
                  timestamp so a successful build forces a fresh fetch of
                  f2dc-data.json.gz. */}
              <CatalogSpa
                key={`${name}:${p.last_build_at ?? "never"}:${viewerKey}`}
                name={p.name}
                compact={!focusView}
                project={p}
              />
            </Card>
          ) : (
            <Card className="flex items-center justify-between gap-3 border-dashed bg-card/40 p-4">
              <div>
                <h3 className="text-sm font-medium">
                  Catalog viewer — not built yet
                </h3>
                <p className="text-xs text-muted-foreground">
                  Run a build to populate{" "}
                  <code className="font-mono">/data/reports/{name}/f2dc/</code>{" "}
                  for this project. The catalog SPA will then load here,
                  fetching the external gzip data payload.
                </p>
              </div>
              {canRun && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => regen.mutate()}
                  disabled={regen.isPending}
                >
                  {regen.isPending ? (
                    <>
                      <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                      Queued…
                    </>
                  ) : (
                    <>
                      <Play className="mr-1.5 h-3.5 w-3.5" />
                      Run now
                    </>
                  )}
                </Button>
              )}
            </Card>
          )}

          {p.last_error && (
            <Card className="border-destructive/40 bg-destructive/5 p-4">
              <h3 className="text-sm font-medium text-destructive">
                Last build error
              </h3>
              <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words font-mono text-xs text-foreground/80">
                {p.last_error}
              </pre>
            </Card>
          )}
        </>
      )}
    </div>
  );
}

/**
 * In-progress lock — the f2dc twin of the f2dq detail page's overlay.
 * Replaces the whole catalog body (stats + viewer) while a regeneration is
 * queued or running so a half-written build is never browsable; it clears
 * itself when the /regen-status poll flips to success/error.
 */
function GeneratingOverlay({ startedAt }: { startedAt?: string | null }) {
  return (
    <div
      className="flex min-h-0 flex-1 flex-col items-center justify-center gap-4 bg-gradient-to-b from-card/40 to-background px-6 py-16"
      data-testid="f2dc-generating-overlay"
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
          Generating fresh catalog data…
        </h2>
        <p className="mt-2 text-sm text-muted-foreground">
          dbt compile and the catalog site build are running. Open and Run
          stay locked until this finishes so you never land on a half-built
          view.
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