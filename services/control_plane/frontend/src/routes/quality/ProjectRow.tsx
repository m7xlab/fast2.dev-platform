import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { Play, Loader2, ChevronRight, AlertTriangle, CheckCircle2, Hourglass } from "lucide-react";
import { Badge } from "@/components/Badge";
import { Button } from "@/components/Button";
import { toast } from "@/components/Toast";
import { api } from "@/lib/api";
import { cn, formatDateRelative } from "@/lib/utils";
import { useCapabilities } from "@/stores/auth";
import type { QualityProject } from "@/routes/quality/ProjectCard";

export type ProjectStatusKey = "success" | "error" | "running" | "never" | "waiting_for_data";

export function projectStatusKey(p: QualityProject): ProjectStatusKey {
  if (p.waiting_for_data) return "waiting_for_data";
  const s = p.last_status;
  if (s === "success" || s === "error" || s === "running") return s;
  return "never";
}

const TONE: Record<ProjectStatusKey, "success" | "destructive" | "info" | "neutral"> = {
  success: "success",
  error: "destructive",
  running: "info",
  never: "neutral",
  waiting_for_data: "info",
};

const LABEL: Record<ProjectStatusKey, string> = {
  success: "ok",
  error: "error",
  running: "running",
  never: "never run",
  waiting_for_data: "no data yet",
};

export function ProjectStatusBadge({ project }: { project: QualityProject }) {
  const key = projectStatusKey(project);
  return (
    <Badge tone={TONE[key]} className="shrink-0" title={project.last_error ?? project.status_message ?? undefined}>
      {key === "running" && <Loader2 className="mr-1 h-3 w-3 animate-spin" />}
      {key === "success" && <CheckCircle2 className="mr-1 h-3 w-3" />}
      {key === "error" && <AlertTriangle className="mr-1 h-3 w-3" />}
      {key === "waiting_for_data" && <Hourglass className="mr-1 h-3 w-3" />}
      {LABEL[key]}
    </Badge>
  );
}

function Count({ value, tone }: { value: number; tone: "destructive" | "warning" | "neutral" }) {
  return (
    <span
      className={cn(
        "font-mono tabular-nums",
        value === 0 && "text-muted-foreground",
        value > 0 && tone === "destructive" && "font-semibold text-destructive",
        value > 0 && tone === "warning" && "font-semibold text-warning",
      )}
    >
      {value}
    </span>
  );
}

export function ProjectTable({ projects }: { projects: QualityProject[] }) {
  return (
    <div className="overflow-x-auto rounded-lg border border-border bg-card">
      <table className="w-full min-w-[720px] text-sm">
        <thead className="border-b border-border bg-muted/40 text-left text-xs uppercase tracking-wide text-muted-foreground">
          <tr>
            <th className="px-4 py-2.5 font-medium">Project</th>
            <th className="px-3 py-2.5 font-medium">Status</th>
            <th className="px-3 py-2.5 text-right font-medium">Alerts</th>
            <th className="px-3 py-2.5 text-right font-medium">Drift</th>
            <th className="px-3 py-2.5 text-right font-medium">Tests</th>
            <th className="px-3 py-2.5 font-medium">Last run</th>
            <th className="px-3 py-2.5 font-medium">Schedule</th>
            <th className="px-4 py-2.5" aria-label="Actions" />
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {projects.map((p) => (
            <ProjectRow key={p.name} project={p} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ProjectRow({ project }: { project: QualityProject }) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { canRun } = useCapabilities();
  const key = projectStatusKey(project);
  const canOpen = key === "success" || key === "waiting_for_data";
  const href = `/f2dq/${encodeURIComponent(project.name)}`;

  const regen = useMutation({
    mutationFn: () =>
      api.post<{ status: string }>(`/api/f2dq/projects/${encodeURIComponent(project.name)}/regenerate`),
    onSuccess: () => {
      toast.success(`Run started for ${project.name}`);
      qc.invalidateQueries({ queryKey: ["quality-projects"] });
    },
    onError: (err: Error) => toast.error(err?.message || `Failed to start run for ${project.name}`),
  });
  const busy = regen.isPending || key === "running";

  return (
    <tr
      className={cn("group transition-colors", canOpen && "cursor-pointer hover:bg-muted/40")}
      onClick={(e) => {
        if (!canOpen) return;
        if ((e.target as HTMLElement).closest("button,a")) return;
        navigate(href);
      }}
    >
      <td className="max-w-[320px] px-4 py-2.5">
        <div className="flex items-center gap-2">
          {canOpen ? (
            <Link to={href} className="line-clamp-2 [overflow-wrap:anywhere] font-medium hover:underline" title={project.name}>
              {project.name}
            </Link>
          ) : (
            <span className="line-clamp-2 [overflow-wrap:anywhere] font-medium" title={project.name}>{project.name}</span>
          )}
          {project.enabled === false && <Badge tone="neutral">disabled</Badge>}
        </div>
      </td>
      <td className="px-3 py-2.5">
        <ProjectStatusBadge project={project} />
      </td>
      <td className="px-3 py-2.5 text-right">
        <Count value={project.alert_count ?? 0} tone="destructive" />
      </td>
      <td className="px-3 py-2.5 text-right">
        <Count value={project.schema_drift_count ?? 0} tone="warning" />
      </td>
      <td className="px-3 py-2.5 text-right">
        <Count value={project.test_count ?? 0} tone="neutral" />
      </td>
      <td className="whitespace-nowrap px-3 py-2.5 text-muted-foreground">
        {project.last_run_at ? formatDateRelative(project.last_run_at) : "never"}
      </td>
      <td className="whitespace-nowrap px-3 py-2.5 font-mono text-xs text-muted-foreground">
        {project.schedule_enabled === false ? "manual" : project.cron || "—"}
      </td>
      <td className="px-4 py-2.5">
        <div className="flex items-center justify-end gap-1.5">
          {canRun && (
            <Button
              size="sm"
              variant="outline"
              className="h-7 px-2.5 text-xs"
              disabled={busy}
              onClick={() => regen.mutate()}
              title="Run quality checks now"
            >
              {busy ? <Loader2 className="mr-1 h-3 w-3 animate-spin" /> : <Play className="mr-1 h-3 w-3" />}
              {busy ? "Running" : "Run"}
            </Button>
          )}
          <ChevronRight
            className={cn("h-4 w-4 text-muted-foreground", canOpen ? "opacity-60 group-hover:opacity-100" : "opacity-0")}
            aria-hidden
          />
        </div>
      </td>
    </tr>
  );
}
