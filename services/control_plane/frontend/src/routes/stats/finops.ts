import { useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

export type Row = Record<string, unknown>;

export interface FinopsRun {
  status: "ok" | "failed";
  finished_at: string;
  duration_seconds?: number | null;
  problems?: string[];
}

export interface FinopsConfig {
  mode: "invoiced" | "estimated";
  billing_export_enabled: boolean;
  report_time_zone: string;
  views: Record<string, string>;
  last_run: FinopsRun | null;
}

export interface WeeklyKpi {
  currency: string | null;
  weekly_limit: number | null;
  current_week_cost: number | null;
  current_week_pace: number | null;
  prev_week_cost: number | null;
  pace_vs_limit_pct: number | null;
  pace_vs_prev_week_pct: number | null;
  alert_status: "ok" | "warning" | "alert";
}

export interface FinopsSummary {
  mode: "invoiced" | "estimated";
  currency: string | null;
  spend_mtd: number | null;
  compute_mtd: number | null;
  storage_mtd: number | null;
  month_forecast: number | null;
  weekly: WeeklyKpi | null;
  query_cost_period: number | null;
  query_count_period: number | null;
  cache_hit_ratio: number | null;
  unique_users_period: number | null;
  storage_monthly_forecast: number | null;
  logical_gib: number | null;
  physical_gib: number | null;
  dataset_count: number | null;
  potential_savings: number | null;
  recommendation_count: number | null;
  date_from: string;
  date_to: string;
  time_zone: string;
}

export interface FinopsFilterOptions {
  projects: string[];
  users: string[];
  models: string[];
  time_zones: { value: string; label: string }[];
}

export const FILTER_KEYS = ["range", "date_from", "date_to", "project", "user", "model", "time_zone"] as const;
export type FilterKey = (typeof FILTER_KEYS)[number];
export type Filters = Partial<Record<FilterKey, string>>;

export const TABS = [
  { key: "overview", label: "Overview" },
  { key: "compute", label: "Compute" },
  { key: "users", label: "Users" },
  { key: "dbt", label: "dbt models" },
  { key: "storage", label: "Storage" },
  { key: "savings", label: "Savings" },
] as const;
export type TabKey = (typeof TABS)[number]["key"];

const STALE = 5 * 60 * 1000;

export function useFinopsState() {
  const [params, setParams] = useSearchParams();
  const filters = useMemo(() => {
    const out: Filters = {};
    for (const k of FILTER_KEYS) {
      const v = params.get(k);
      if (v) out[k] = v;
    }
    return out;
  }, [params]);
  const tab = (TABS.find((t) => t.key === params.get("tab"))?.key ?? "overview") as TabKey;

  const update = (patch: Partial<Record<FilterKey | "tab", string | undefined>>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) {
      if (v) next.set(k, v);
      else next.delete(k);
    }
    setParams(next, { replace: true });
  };
  return { filters, tab, update };
}

function qs(filters: Filters): string {
  const p = new URLSearchParams();
  for (const k of FILTER_KEYS) if (filters[k]) p.set(k, filters[k] as string);
  const s = p.toString();
  return s ? `?${s}` : "";
}

export function useFinopsConfig() {
  return useQuery({
    queryKey: ["finops-config"],
    queryFn: () => api.get<FinopsConfig>("/api/stats/finops/config"),
    staleTime: 60_000,
    retry: false,
  });
}

export function useFinopsSummary(filters: Filters) {
  return useQuery({
    queryKey: ["finops-summary", filters],
    queryFn: () => api.get<FinopsSummary>(`/api/stats/finops/summary${qs(filters)}`),
    staleTime: STALE,
  });
}

export function useFinopsFilters() {
  return useQuery({
    queryKey: ["finops-filters"],
    queryFn: () => api.get<FinopsFilterOptions>("/api/stats/finops/filters"),
    staleTime: STALE,
  });
}

export function useFinopsView<T extends Row = Row>(name: string, filters: Filters, enabled = true) {
  return useQuery({
    queryKey: ["finops-view", name, filters],
    queryFn: () => api.get<{ rows: T[]; count: number }>(`/api/stats/finops/views/${name}${qs(filters)}`),
    staleTime: STALE,
    enabled,
    select: (d) => d.rows,
  });
}

export const num = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) ? v : Number(v) || 0);

export function money(v: unknown, currency: string | null | undefined): string {
  if (v === null || v === undefined || v === "") return "—";
  const n = num(v);
  const abs = Math.abs(n);
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency: currency || "USD",
    minimumFractionDigits: abs >= 100 ? 0 : 2,
    maximumFractionDigits: abs >= 100 ? 0 : abs < 1 && abs > 0 ? 3 : 2,
  }).format(n);
}

export function compactMoney(v: unknown, currency: string | null | undefined): string {
  return new Intl.NumberFormat(undefined, {
    style: "currency",
    currency: currency || "USD",
    notation: "compact",
    maximumFractionDigits: 1,
  }).format(num(v));
}

export function bytes(v: unknown): string {
  const n = num(v);
  if (!n) return "0 B";
  const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  const i = Math.min(units.length - 1, Math.floor(Math.log(Math.abs(n)) / Math.log(1024)));
  return `${(n / 1024 ** i).toFixed(i > 2 ? 1 : 0)} ${units[i]}`;
}

export function gib(v: unknown): string {
  return bytes(num(v) * 1024 ** 3);
}

export function pct(v: unknown, digits = 0): string {
  if (v === null || v === undefined) return "—";
  return `${(num(v) * 100).toFixed(digits)}%`;
}

export function signedPct(v: unknown): string {
  if (v === null || v === undefined) return "—";
  const n = num(v) * 100;
  return `${n > 0 ? "+" : ""}${n.toFixed(0)}%`;
}

export function day(v: unknown): string {
  if (!v) return "";
  const d = new Date(String(v).length <= 10 ? `${v}T00:00:00` : String(v));
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function dateTime(v: unknown): string {
  if (!v) return "—";
  return new Date(String(v)).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function duration(seconds: unknown): string {
  const s = num(seconds);
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)} s`;
  if (s < 3600) return `${Math.floor(s / 60)} m ${Math.round(s % 60)} s`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} m`;
}
