import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Info } from "lucide-react";
import { Badge } from "@/components/Badge";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { DailyBars } from "./charts";
import { ChartCard, DataTable, KpiTile, type Column } from "./parts";
import { bytes, duration, num, type Row } from "./finops";

const STALE = 5 * 60_000;
const RANGES = [7, 30, 90] as const;
const TABS = [
  { key: "storage", label: "Storage" },
  { key: "queries", label: "Queries" },
  { key: "dbt", label: "dbt runs" },
] as const;
type TabKey = (typeof TABS)[number]["key"];

export interface MotherduckConfig {
  warehouse: "motherduck";
  database: string;
  query_history: boolean;
  max_days: number;
}

interface Rows {
  rows: Row[];
  count: number;
}

interface Queries {
  available: boolean;
  days: number;
  reason?: string;
  daily?: Row[];
  users?: Row[];
  slowest?: Row[];
}

export function useMotherduckConfig() {
  return useQuery({
    queryKey: ["motherduck-config"],
    queryFn: () => api.get<MotherduckConfig>("/api/stats/motherduck/config"),
    staleTime: 60_000,
    retry: false,
  });
}

function useMd<T>(path: string, days?: number, enabled = true) {
  const qs = days ? `?days=${days}` : "";
  return useQuery({
    queryKey: ["motherduck", path, days],
    queryFn: () => api.get<T>(`/api/stats/motherduck/${path}${qs}`),
    staleTime: STALE,
    enabled,
  });
}

export function MotherduckStats({ config }: { config: MotherduckConfig }) {
  const [tab, setTab] = useState<TabKey>("storage");
  const [days, setDays] = useState<number>(30);

  return (
    <div className="space-y-4 p-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">MotherDuck</h1>
          <p className="text-sm text-muted-foreground">Storage, query activity and dbt run times for the data warehouse.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="neutral">{config.database || "MotherDuck"}</Badge>
          {!config.query_history && (
            <Badge tone="info" title="MotherDuck offers query history on the Business plan only">
              No query history on this plan
            </Badge>
          )}
        </div>
      </header>

      <div className="flex rounded-md border border-border p-0.5 w-fit" role="group" aria-label="Date range">
        {RANGES.map((d) => (
          <button
            key={d}
            type="button"
            aria-pressed={days === d}
            onClick={() => setDays(d)}
            className={cn("rounded px-2.5 py-1 text-xs", days === d ? "bg-muted font-medium" : "text-muted-foreground hover:text-foreground")}
          >
            {d}d
          </button>
        ))}
      </div>

      <nav className="flex gap-1 overflow-x-auto border-b border-border" role="tablist" aria-label="MotherDuck sections">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            onClick={() => setTab(t.key)}
            className={cn(
              "-mb-px whitespace-nowrap border-b-2 px-3 py-2 text-sm",
              tab === t.key ? "border-primary font-medium text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {t.label}
          </button>
        ))}
      </nav>

      {tab === "storage" && <StorageTab days={days} />}
      {tab === "queries" && <QueriesTab days={days} />}
      {tab === "dbt" && <DbtTab days={days} />}
    </div>
  );
}

const STORAGE_COLUMNS: Column[] = [
  { key: "database_name", label: "Database" },
  { key: "user_name", label: "Owner" },
  { key: "active_bytes", label: "Active", kind: "bytes" },
  { key: "historical_bytes", label: "Historical", kind: "bytes" },
  { key: "retained_for_clone_bytes", label: "Kept for clones", kind: "bytes" },
  { key: "failsafe_bytes", label: "Fail-safe", kind: "bytes" },
  { key: "total_bytes", label: "Total", kind: "bytes" },
  { key: "computed_ts", label: "Measured", kind: "datetime" },
];

function sumBy(rows: Row[], key: string): number {
  return rows.reduce((acc, r) => acc + num(r[key]), 0);
}

function perDay(rows: Row[], key: string): Row[] {
  const byDay = new Map<string, number>();
  for (const r of rows) {
    const d = String(r.day).slice(0, 10);
    byDay.set(d, (byDay.get(d) ?? 0) + num(r[key]));
  }
  return [...byDay.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([d, v]) => ({ day: d, [key]: v }));
}

function StorageTab({ days }: { days: number }) {
  const storage = useMd<Rows>("storage");
  const trend = useMd<Rows>("storage_trend", days);
  const rows = storage.data?.rows ?? [];
  const trendRows = perDay(trend.data?.rows ?? [], "total_bytes");

  return (
    <div className="space-y-4">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <KpiTile label="Total storage" value={bytes(sumBy(rows, "total_bytes"))} loading={storage.isLoading} />
        <KpiTile label="Active" value={bytes(sumBy(rows, "active_bytes"))} loading={storage.isLoading} />
        <KpiTile
          label="Fail-safe"
          value={bytes(sumBy(rows, "failsafe_bytes"))}
          sub="Deleted data MotherDuck still keeps"
          loading={storage.isLoading}
        />
        <KpiTile label="Databases" value={rows.length} loading={storage.isLoading} />
      </div>
      <ChartCard
        title="Storage over time"
        hint="All databases, one measurement per day. MotherDuck keeps 30 days of history."
        loading={trend.isLoading}
        error={trend.error}
        empty={!trendRows.length}
        chart={<DailyBars rows={trendRows} valueKey="total_bytes" format={bytes} axisFormat={bytes} label="Storage" />}
        table={
          <DataTable
            rows={trend.data?.rows ?? []}
            columns={[
              { key: "day", label: "Day", kind: "date" },
              { key: "database_name", label: "Database" },
              { key: "active_bytes", label: "Active", kind: "bytes" },
              { key: "total_bytes", label: "Total", kind: "bytes" },
            ]}
          />
        }
      />
      <ChartCard
        title="Databases"
        hint="Refreshed by MotherDuck every 1–6 hours."
        loading={storage.isLoading}
        error={storage.error}
        empty={!rows.length}
        table={<DataTable rows={rows} columns={STORAGE_COLUMNS} />}
      />
    </div>
  );
}

function QueriesTab({ days }: { days: number }) {
  const q = useMd<Queries>("queries", days);
  if (q.data && !q.data.available) {
    return (
      <div className="flex items-start gap-2 rounded-md border border-border bg-muted/40 p-3 text-xs text-muted-foreground">
        <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" />
        {q.data.reason ?? "Query history is not available on this MotherDuck plan."} Storage and dbt run times still work.
      </div>
    );
  }
  const daily = q.data?.daily ?? [];
  const users = q.data?.users ?? [];
  return (
    <div className="space-y-4">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <KpiTile label="Queries" value={sumBy(daily, "queries").toLocaleString()} loading={q.isLoading} />
        <KpiTile label="Failed" value={sumBy(daily, "failed").toLocaleString()} loading={q.isLoading} />
        <KpiTile label="Execution time" value={duration(sumBy(daily, "execution_seconds"))} loading={q.isLoading} />
        <KpiTile
          label="Waiting time"
          value={duration(sumBy(daily, "wait_seconds"))}
          sub="Time queries waited for a free duckling"
          loading={q.isLoading}
        />
      </div>
      <ChartCard
        title="Queries per day"
        loading={q.isLoading}
        error={q.error}
        empty={!daily.length}
        chart={<DailyBars rows={daily} valueKey="queries" format={(v) => num(v).toLocaleString()} axisFormat={(v) => num(v).toLocaleString()} label="Queries" />}
        table={
          <DataTable
            rows={daily}
            columns={[
              { key: "day", label: "Day", kind: "date" },
              { key: "queries", label: "Queries", kind: "number" },
              { key: "failed", label: "Failed", kind: "number" },
              { key: "execution_seconds", label: "Execution", kind: "duration" },
              { key: "wait_seconds", label: "Waiting", kind: "duration" },
            ]}
          />
        }
      />
      <ChartCard
        title="Users"
        loading={q.isLoading}
        error={q.error}
        empty={!users.length}
        table={
          <DataTable
            rows={users}
            columns={[
              { key: "user_name", label: "User" },
              { key: "queries", label: "Queries", kind: "number" },
              { key: "failed", label: "Failed", kind: "number" },
              { key: "execution_seconds", label: "Execution", kind: "duration" },
              { key: "wait_seconds", label: "Waiting", kind: "duration" },
              { key: "last_query", label: "Last query", kind: "datetime" },
            ]}
          />
        }
      />
      <ChartCard
        title="Slowest queries"
        loading={q.isLoading}
        error={q.error}
        empty={!(q.data?.slowest ?? []).length}
        table={
          <DataTable
            rows={q.data?.slowest ?? []}
            columns={[
              { key: "start_time", label: "Started", kind: "datetime" },
              { key: "user_name", label: "User" },
              { key: "query_type", label: "Type" },
              { key: "instance_type", label: "Duckling" },
              { key: "elapsed_seconds", label: "Elapsed", kind: "duration" },
              { key: "wait_seconds", label: "Waiting", kind: "duration" },
              { key: "error_type", label: "Error" },
              { key: "query_text", label: "Query", kind: "query" },
            ]}
          />
        }
      />
    </div>
  );
}

function DbtTab({ days }: { days: number }) {
  const runs = useMd<Rows>("dbt", days);
  const rows = runs.data?.rows ?? [];
  const models = rows.filter((r) => r.resource_type === "model");
  return (
    <div className="space-y-4">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <KpiTile label="Models" value={models.length} loading={runs.isLoading} />
        <KpiTile label="Task runs" value={sumBy(rows, "runs").toLocaleString()} loading={runs.isLoading} />
        <KpiTile label="Failed runs" value={sumBy(rows, "failed").toLocaleString()} loading={runs.isLoading} />
        <KpiTile
          label="Slowest model (avg)"
          value={models.length ? duration(Math.max(...models.map((r) => num(r.avg_seconds)))) : "—"}
          loading={runs.isLoading}
        />
      </div>
      <ChartCard
        title="dbt tasks"
        hint="Run time of each dbt model, seed, snapshot and test task in the Airflow DAGs (end-to-end test runs excluded). Includes task start-up time."
        loading={runs.isLoading}
        error={runs.error}
        empty={!rows.length}
        table={
          <DataTable
            rows={rows}
            columns={[
              { key: "node", label: "Node" },
              { key: "resource_type", label: "Type" },
              { key: "dag_id", label: "DAG" },
              { key: "runs", label: "Runs", kind: "number" },
              { key: "failed", label: "Failed", kind: "number" },
              { key: "avg_seconds", label: "Avg", kind: "duration" },
              { key: "max_seconds", label: "Max", kind: "duration" },
              { key: "last_run", label: "Last run", kind: "datetime" },
            ]}
          />
        }
      />
    </div>
  );
}
