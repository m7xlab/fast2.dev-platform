import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, Pencil, Power, X } from "lucide-react";
import { Button } from "@/components/Button";
import { toast } from "@/components/Toast";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useCapabilities } from "@/stores/auth";

/**
 * Per-project schedule editor shared by the f2dq and f2dc detail views.
 *
 * Writes the SAME settings store the cards read: `PATCH
 * /api/{f2dq,f2dc}/projects/<name>/settings` → `schedule_enabled` /
 * `cron` columns (see `app/routers/{f2dq,f2dc}.py: patch_settings`).
 * On success the react-query caches for the list + detail payloads are
 * invalidated, so the `0 6 * * *` line on the card and in the sidebar
 * re-renders from the persisted value.
 *
 * Capability gate: Administrators only (`canEditSchedule`) — mirrored
 * server-side by `require_admin` on the PATCH endpoint. Viewers and
 * Users get the read-only schedule line. When the schedule is disabled
 * the project is manual-run only ("Run now" still works for
 * Administrators + Users); the APScheduler job is removed server-side.
 */

type Feature = "f2dq" | "f2dc";

/** Field bounds for a standard 5-field cron (minute hour dom month dow). */
const FIELD_RANGES: Array<[number, number]> = [
  [0, 59],
  [0, 23],
  [1, 31],
  [1, 12],
  [0, 7],
];

function matchField(field: string, min: number, max: number): boolean {
  // comma-separated terms; each term: * | ? | a | a-b | */n | a/n | a-b/n
  return field.split(",").every((term) => {
    const parts = term.split("/");
    if (parts.length > 2) return false;
    const [body, step] = parts;
    if (step !== undefined && (!/^\d+$/.test(step) || Number(step) < 1)) return false;
    if (body === "*" || body === "?") return true;
    const range = body.match(/^(\d+)-(\d+)$/);
    if (range) {
      const a = Number(range[1]);
      const b = Number(range[2]);
      return a >= min && b <= max && a <= b;
    }
    if (/^\d+$/.test(body)) {
      const v = Number(body);
      return v >= min && v <= max;
    }
    return false;
  });
}

/**
 * Client-side pre-check so obviously wrong input gets instant feedback.
 * The server (croniter) stays the authority and its 400 is surfaced too.
 */
export function isValidCron(expr: string): boolean {
  const fields = expr.trim().split(/\s+/);
  if (fields.length !== 5) return false;
  return fields.every((f, i) => matchField(f, FIELD_RANGES[i][0], FIELD_RANGES[i][1]));
}

interface Props {
  feature: Feature;
  projectName: string;
  cron: string;
  scheduleEnabled: boolean;
  /** Sidebar variant — tighter spacing for the 232px f2dq detail rail. */
  compact?: boolean;
  /**
   * `sidebar` (default) uses the `--sidebar-*` tokens for the dark f2dq
   * rail; `card` uses the regular `--foreground`/`--muted-foreground`
   * tokens for light Cards (f2dc "Site" card) — the sidebar foreground
   * is near-white and would vanish on a light card.
   */
  variant?: "sidebar" | "card";
}

export function ScheduleEditor({
  feature,
  projectName,
  cron,
  scheduleEnabled,
  compact,
  variant = "sidebar",
}: Props) {
  const { canEditSchedule } = useCapabilities();
  const qc = useQueryClient();
  const onCard = variant === "card";

  const [editing, setEditing] = useState(false);
  const [draftCron, setDraftCron] = useState(cron);
  const [draftEnabled, setDraftEnabled] = useState(scheduleEnabled);
  const [error, setError] = useState<string | null>(null);

  // Re-sync the draft whenever the persisted values change (or the editor
  // is re-opened after a save elsewhere).
  useEffect(() => {
    if (!editing) {
      setDraftCron(cron);
      setDraftEnabled(scheduleEnabled);
      setError(null);
    }
  }, [editing, cron, scheduleEnabled]);

  const save = useMutation({
    mutationFn: (vars: { cron: string; enabled: boolean }) =>
      api.patch<{ cron: string; schedule_enabled: boolean }>(
        `/api/${feature}/projects/${encodeURIComponent(projectName)}/settings`,
        { cron: vars.cron, enabled: vars.enabled },
      ),
    onSuccess: () => {
      toast.success(
        draftEnabled
          ? "Schedule updated"
          : "Schedule disabled — manual runs only",
      );
      setEditing(false);
      setError(null);
      qc.invalidateQueries({ queryKey: ["quality-projects"] });
      qc.invalidateQueries({ queryKey: ["quality-project", projectName] });
      qc.invalidateQueries({ queryKey: ["catalog-projects"] });
      qc.invalidateQueries({ queryKey: ["catalog-project", projectName] });
    },
    onError: (err: Error) => {
      setError(err?.message || "Saving the schedule failed");
    },
  });

  const onSave = () => {
    const value = draftCron.trim();
    if (!isValidCron(value)) {
      setError(
        "Enter a 5-field cron expression (minute hour day month weekday), e.g. 0 6 * * *",
      );
      return;
    }
    setError(null);
    save.mutate({ cron: value, enabled: draftEnabled });
  };

  if (!canEditSchedule || !editing) {
    // The whole line is the affordance, not just the tiny pencil: the
    // label + cron + state read as one block and clicking anywhere on it
    // (Administrators only) opens the editor in place.
    const openEditor = () => {
      setDraftCron(cron);
      setDraftEnabled(scheduleEnabled);
      setError(null);
      setEditing(true);
    };
    return (
      <div
        className={cn(
          "flex items-center gap-2 rounded-md",
          compact && "flex-wrap",
          canEditSchedule &&
            (onCard
              ? "-mx-1 cursor-pointer px-1 hover:bg-muted"
              : "-mx-1 cursor-pointer px-1 hover:bg-sidebar-accent"),
        )}
        onClick={canEditSchedule ? openEditor : undefined}
        onKeyDown={
          canEditSchedule
            ? (e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  openEditor();
                }
              }
            : undefined
        }
        role={canEditSchedule ? "button" : undefined}
        tabIndex={canEditSchedule ? 0 : undefined}
        title={canEditSchedule ? "Edit schedule (Administrators only)" : undefined}
        data-testid={`schedule-line-${feature}`}
      >
        <span
          className={cn(
            "min-w-0 break-all font-mono text-xs",
            onCard ? "text-foreground" : "text-sidebar-foreground",
          )}
        >
          {cron || "—"}
        </span>
        <span
          className={cn(
            "shrink-0 text-[11px]",
            scheduleEnabled
              ? onCard
                ? "text-foreground"
                : "text-sidebar-foreground"
              : "font-medium text-destructive",
          )}
        >
          {scheduleEnabled ? "enabled" : "disabled · manual only"}
        </span>
        {canEditSchedule && (
          <Button
            size="sm"
            variant="outline"
            className={cn(
              "h-6 shrink-0 gap-1 px-2 text-[11px]",
              onCard
                ? ""
                : "border-sidebar-border text-sidebar-foreground hover:bg-sidebar-accent",
            )}
            onClick={(e) => {
              e.stopPropagation();
              openEditor();
            }}
            title="Edit schedule (Administrators only)"
            aria-label="Edit schedule"
            data-testid={`schedule-edit-${feature}`}
          >
            <Pencil className="h-3 w-3" />
            Edit
          </Button>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-1.5" data-testid={`schedule-editor-${feature}`}>
      <input
        type="text"
        value={draftCron}
        onChange={(e) => {
          setDraftCron(e.target.value);
          setError(null);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") onSave();
          if (e.key === "Escape") setEditing(false);
        }}
        spellCheck={false}
        aria-label="Cron schedule"
        className={cn(
          "w-full rounded-md border bg-background px-2 py-1 font-mono text-[11px] text-foreground",
          onCard ? "border-border" : "border-sidebar-border",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          error && "border-destructive",
        )}
      />
      <label
        className={cn(
          "flex cursor-pointer items-center gap-1.5 text-[10px]",
          onCard ? "text-foreground/80" : "text-sidebar-foreground/80",
        )}
      >
        <input
          type="checkbox"
          checked={draftEnabled}
          onChange={(e) => setDraftEnabled(e.target.checked)}
          className="h-3 w-3 accent-primary"
          data-testid={`schedule-enabled-${feature}`}
        />
        Schedule enabled
        <span className={onCard ? "text-muted-foreground" : "text-sidebar-foreground/50"}>
          {draftEnabled ? "" : "— manual runs only"}
        </span>
      </label>
      {error && (
        <p
          className="text-[10px] text-destructive"
          role="alert"
          data-testid={`schedule-error-${feature}`}
        >
          {error}
        </p>
      )}
      <div className="flex items-center gap-1.5 pt-0.5">
        <Button
          size="sm"
          className="h-6 px-2 text-[11px]"
          onClick={onSave}
          disabled={save.isPending}
          data-testid={`schedule-save-${feature}`}
        >
          {save.isPending ? "Saving…" : (<><Check className="h-3 w-3" />Save</>)}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          className={cn(
            "h-6 px-2 text-[11px]",
            onCard ? "text-muted-foreground" : "text-sidebar-foreground/70",
          )}
          onClick={() => setEditing(false)}
          disabled={save.isPending}
        >
          <X className="h-3 w-3" />
          Cancel
        </Button>
        {!draftEnabled && (
          <Power className="h-3 w-3 shrink-0 text-destructive" aria-hidden />
        )}
      </div>
    </div>
  );
}
