import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { CheckCircle2, Loader2, Search, TrendingDown, TrendingUp, ChevronRight } from "lucide-react";
import { Card } from "@/components/Card";
import { api } from "@/lib/api";
import { cn, formatNumber } from "@/lib/utils";
import { type RawOverviewRow, normalizeModel, shortModel } from "@/routes/quality/OverviewPanel";

/**
 * Anomalies grouped by table + column + metric. One row per monitored
 * signal (not one per flagged time window) with the most recent z-score,
 * last value vs. rolling average and how many windows were flagged.
 */

interface AnomalyGroup {
  key: string;
  model: string;
  column: string;
  metric: string;
  count: number;
  latest: string;
  z: number | null;
  lastValue: number | null;
  avg: number | null;
}

function parse(v: unknown): Record<string, unknown> {
  if (v && typeof v === "object") return v as Record<string, unknown>;
  if (typeof v !== "string") return {};
  try {
    return JSON.parse(v) ?? {};
  } catch {
    return {};
  }
}

function num(v: unknown): number | null {
  if (v == null || v === "" || v === "None") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function compact(v: number | null): string {
  if (v == null) return "—";
  const abs = Math.abs(v);
  if (abs >= 1e6) return Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(v);
  if (abs >= 100) return formatNumber(Math.round(v));
  return String(Math.round(v * 100) / 100);
}

type SortKey = "latest" | "severity" | "count";

export function AnomaliesPanel() {
  const { name = "" } = useParams<{ name: string }>();
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<SortKey>("latest");

  const overview = useQuery({
    queryKey: ["f2dq-overview", name],
    queryFn: () => api.get<RawOverviewRow[]>(`/api/f2dq/projects/${encodeURIComponent(name)}/overview`),
    enabled: Boolean(name),
    retry: false,
    staleTime: 60_000,
  });

  const groups = useMemo<AnomalyGroup[]>(() => {
    const rows = Array.isArray(overview.data) ? overview.data : [];
    const map = new Map<string, AnomalyGroup>();
    for (const r of rows) {
      if (r?.type !== "anomaly" || !r.table_name) continue;
      const d = parse(r.data);
      const model = normalizeModel(r.table_name);
      const column = r.column_name ?? "";
      const metric = String(d.metric ?? "");
      const key = `${model}|${column}|${metric}`;
      const twe = String(d.time_window_end ?? "");
      const g = map.get(key) ?? {
        key, model, column, metric, count: 0, latest: "", z: null, lastValue: null, avg: null,
      };
      g.count += 1;
      if (twe > g.latest) {
        g.latest = twe;
        g.z = num(d.z_score_value);
        g.lastValue = num(d.last_value);
        g.avg = num(d.last_avg);
      }
      map.set(key, g);
    }
    return Array.from(map.values());
  }, [overview.data]);

  const q = query.trim().toLowerCase();
  const visible = groups
    .filter((g) => !q || g.model.includes(q) || g.column.toLowerCase().includes(q) || g.metric.toLowerCase().includes(q))
    .sort((a, b) => {
      if (sort === "severity") return Math.abs(b.z ?? 0) - Math.abs(a.z ?? 0);
      if (sort === "count") return b.count - a.count;
      return b.latest.localeCompare(a.latest) || Math.abs(b.z ?? 0) - Math.abs(a.z ?? 0);
    });
  const tables = new Set(groups.map((g) => g.model)).size;
  const totalWindows = groups.reduce((n, g) => n + g.count, 0);

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold tracking-tight">Anomalies</h1>
        <p className="text-sm text-muted-foreground">
          {groups.length
            ? `${groups.length} signals across ${tables} tables deviate from their rolling average (${formatNumber(totalWindows)} flagged windows).`
            : "Metrics that deviate from their rolling average by more than the configured z-score."}
        </p>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div className="relative w-full sm:w-72">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter by table, column or metric…"
            aria-label="Filter anomalies"
            className="h-8 w-full rounded-md border border-border bg-background pl-8 pr-3 text-sm outline-none placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring"
          />
        </div>
        <select
          value={sort}
          onChange={(e) => setSort(e.target.value as SortKey)}
          aria-label="Sort anomalies"
          className="ml-auto h-8 rounded-md border border-border bg-background px-2 text-xs outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <option value="latest">Sort: most recent</option>
          <option value="severity">Sort: largest deviation</option>
          <option value="count">Sort: most flagged</option>
        </select>
      </div>

      <Card className="overflow-hidden p-0">
        {overview.isLoading ? (
          <div className="flex items-center gap-2 px-4 py-8 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading anomalies…
          </div>
        ) : visible.length === 0 ? (
          <div className="flex flex-col items-center gap-2 px-4 py-12 text-center">
            <CheckCircle2 className="h-6 w-6 text-success" />
            <p className="text-sm font-medium">{groups.length ? "No anomalies match the filter" : "No anomalies detected"}</p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[680px] table-fixed text-sm">
              <thead className="whitespace-nowrap border-b border-border bg-muted/40 text-left text-xs uppercase tracking-wide text-muted-foreground">
                <tr>
                  <th className="px-4 py-2 font-medium">Signal</th>
                  <th className="w-[22%] px-3 py-2 font-medium">Table</th>
                  <th className="w-[140px] px-3 py-2 text-right font-medium">Last / avg</th>
                  <th className="w-[84px] px-3 py-2 text-right font-medium">Z-score</th>
                  <th className="w-[76px] px-3 py-2 text-right font-medium">Flagged</th>
                  <th className="w-[110px] px-3 py-2 font-medium" title="End of the latest flagged window">Window</th>
                  <th className="w-8" />
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {visible.map((g) => {
                  const up = (g.z ?? 0) >= 0;
                  const severe = Math.abs(g.z ?? 0) >= 3;
                  const href = `?tab=tables&model=${encodeURIComponent(g.model)}&section=anomalies`;
                  return (
                    <tr key={g.key} className="group hover:bg-muted/40">
                      <td className="px-4 py-2.5">
                        <Link to={href} className="flex min-w-0 items-center gap-2">
                          {up ? (
                            <TrendingUp className={cn("h-4 w-4 shrink-0", severe ? "text-destructive" : "text-warning")} />
                          ) : (
                            <TrendingDown className={cn("h-4 w-4 shrink-0", severe ? "text-destructive" : "text-warning")} />
                          )}
                          <span className="truncate font-medium" title={`${g.metric}(${g.column || "table"})`}>
                            {g.metric}
                            <span className="text-muted-foreground">({g.column || "table"})</span>
                          </span>
                        </Link>
                      </td>
                      <td className="px-3 py-2.5">
                        <Link to={href} className="block truncate hover:underline" title={g.model}>
                          {shortModel(g.model)}
                        </Link>
                      </td>
                      <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono text-xs tabular-nums">
                        {compact(g.lastValue)}
                        <span className="text-muted-foreground"> / {compact(g.avg)}</span>
                      </td>
                      <td className={cn("px-3 py-2.5 text-right font-mono text-xs font-semibold tabular-nums", severe ? "text-destructive" : "text-warning")}>
                        {g.z == null ? "—" : g.z.toFixed(1)}
                      </td>
                      <td className="px-3 py-2.5 text-right font-mono text-xs tabular-nums">{g.count}</td>
                      <td className="truncate px-3 py-2.5 text-xs text-muted-foreground" title={g.latest}>
                        {g.latest ? g.latest.slice(0, 16).replace(" 00:00", "") : "—"}
                      </td>
                      <td className="pr-3">
                        <ChevronRight className="h-4 w-4 text-muted-foreground opacity-50 group-hover:opacity-100" />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
