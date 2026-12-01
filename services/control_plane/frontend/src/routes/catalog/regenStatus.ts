/**
 * Helpers for /api/f2dc/projects/{name}/regen-status payloads.
 *
 * f2dc counterpart of routes/quality/regenStatus.ts — same contract, so the
 * catalog card and detail page poll / lock exactly like their f2dq twins.
 * The runner emits ``state`` (canonical); ``status`` is accepted as an
 * alias so pollers stay compatible across image bumps.
 */

export interface RegenStatus {
  name?: string;
  state?: string;
  status?: string;
  started_at?: string | null;
  finished_at?: string | null;
  error?: string | null;
  build_id?: number | null;
  trigger?: string;
}

export function regenLiveState(
  live: RegenStatus | null | undefined,
  fallback?: string | null,
): string {
  const fromLive = live?.state || live?.status;
  if (fromLive && fromLive !== "idle") return fromLive;
  return fallback || "never";
}

export function isRegenRunning(
  live: RegenStatus | null | undefined,
  fallback?: string | null,
): boolean {
  return regenLiveState(live, fallback) === "running";
}
