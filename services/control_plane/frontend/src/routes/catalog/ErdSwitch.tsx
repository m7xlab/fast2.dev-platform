import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { toast } from "@/components/Toast";
import { cn } from "@/lib/utils";

/**
 * Per-project switch for the f2dc entity-relationship diagram.
 *
 * PATCH /api/f2dc/projects/{name}/settings {erd_enabled}. A change starts a
 * catalog rebuild on the server, so the card / detail page pick up the
 * running state through their usual /regen-status polling. Administrators
 * only (the endpoint is require_admin); everyone else sees a read-only
 * on/off label.
 */
export function ErdSwitch({
  name,
  enabled,
  editable,
  disabled,
}: {
  name: string;
  enabled: boolean;
  editable: boolean;
  disabled?: boolean;
}) {
  const qc = useQueryClient();
  const mutation = useMutation({
    mutationFn: (next: boolean) =>
      api.patch<{ erd_enabled: boolean; rebuilding: boolean }>(
        `/api/f2dc/projects/${encodeURIComponent(name)}/settings`,
        { erd_enabled: next },
      ),
    onSuccess: (res) => {
      toast.success(
        `ERD ${res.erd_enabled ? "enabled" : "disabled"} for ${name}${
          res.rebuilding ? " — rebuilding the catalog" : ""
        }`,
      );
      qc.invalidateQueries({ queryKey: ["catalog-projects"] });
      qc.invalidateQueries({ queryKey: ["catalog-project", name] });
      qc.invalidateQueries({ queryKey: ["catalog-project-status", name] });
    },
    onError: (err: Error) => {
      toast.error(err?.message || `Could not change the ERD setting for ${name}`);
    },
  });

  if (!editable) {
    return <span className="font-mono">{enabled ? "on" : "off"}</span>;
  }

  const off = disabled || mutation.isPending;
  return (
    <button
      type="button"
      role="switch"
      aria-checked={enabled}
      aria-label={`Entity-relationship diagram for ${name}`}
      title={
        disabled
          ? "Locked while generation is in progress"
          : enabled
          ? "Turn the entity-relationship diagram off"
          : "Turn the entity-relationship diagram on"
      }
      disabled={off}
      onClick={() => mutation.mutate(!enabled)}
      className={cn(
        "relative inline-block h-5 w-9 shrink-0 rounded-full border align-middle transition-colors",
        enabled ? "border-success/50 bg-success/30" : "border-border bg-muted",
        off && "cursor-default opacity-50",
      )}
    >
      <span
        className={cn(
          "absolute top-0.5 h-3.5 w-3.5 rounded-full transition-all",
          enabled ? "left-[18px] bg-success" : "left-0.5 bg-muted-foreground",
        )}
      />
    </button>
  );
}
