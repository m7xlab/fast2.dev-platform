/**
 * Helpers for /api/f2dq/projects/{name}/regen-status payloads.
 *
 * The runner emits both ``state`` (canonical) and ``status`` (SPA alias).
 * Prefer whichever is present so pollers stay compatible across image bumps.
 */

export interface RegenStatus {
  name?: string;
  state?: string;
  status?: string;
  started_at?: string | null;
  finished_at?: string | null;
  error?: string | null;
  run_id?: number | null;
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
