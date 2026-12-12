import { AlertTriangle, CheckCircle2, Info, RotateCcw } from "lucide-react";
import { Badge } from "@/components/Badge";
import { Card, CardContent } from "@/components/Card";
import { useAuth } from "@/stores/auth";
import { cn } from "@/lib/utils";
import {
  TABS,
  dateTime,
  useFinopsConfig,
  useFinopsFilters,
  useFinopsState,
  type FilterKey,
  type FinopsConfig,
} from "@/routes/stats/finops";
import { ComputeTab, DbtTab, OverviewTab, SavingsTab, StorageTab, UsersTab } from "@/routes/stats/tabs";
import { MotherduckStats, useMotherduckConfig } from "@/routes/stats/motherduck";

const PRESETS = [
  { range: "7d", days: 7 },
  { range: "30d", days: 30 },
  { range: "90d", days: 90 },
];

function isoDaysAgo(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toISOString().slice(0, 10);
}

export function Stats() {
  const config = useFinopsConfig();
  const motherduck = useMotherduckConfig();
  const { filters, tab, update } = useFinopsState();

  if (config.isLoading || (!config.data && motherduck.isLoading)) {
    return <div className="p-6 text-sm text-muted-foreground">Loading…</div>;
  }
  if (!config.data && motherduck.data) {
    return <MotherduckStats config={motherduck.data} />;
  }
  if (config.error || !config.data) {
    return (
      <div className="p-6">
        <Card>
          <CardContent className="p-6 text-sm text-muted-foreground">
            Warehouse statistics are not available for this platform.
          </CardContent>
        </Card>
      </div>
    );
  }
  const cfg = config.data;
  const TabBody = { overview: OverviewTab, compute: ComputeTab, users: UsersTab, dbt: DbtTab, storage: StorageTab, savings: SavingsTab }[tab];

  return (
    <div className="space-y-4 p-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">BigQuery FinOps</h1>
          <p className="text-sm text-muted-foreground">Spend, query cost, storage and savings for the data warehouse.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {cfg.mode === "invoiced" ? (
            <Badge tone="success">Invoiced spend</Badge>
          ) : (
            <Badge tone="info" title="No billing export configured: spend is estimated from job and storage metadata">
              Estimated costs
            </Badge>
          )}
          <RunBadge config={cfg} />
        </div>
      </header>

      <RunProblems config={cfg} />
      {cfg.mode === "estimated" && (
        <div className="flex items-start gap-2 rounded-md border border-border bg-muted/40 p-3 text-xs text-muted-foreground">
          <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          Costs are estimated from job metadata (bytes billed at the configured on-demand price) and storage size. Enable the Cloud
          Billing export in the platform configuration to see invoiced spend, weekly limits and currency.
        </div>
      )}

      <FilterBar filters={filters} update={update} />

      <nav className="flex gap-1 overflow-x-auto border-b border-border" role="tablist" aria-label="FinOps sections">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            onClick={() => update({ tab: t.key === "overview" ? undefined : t.key })}
            className={cn(
              "-mb-px whitespace-nowrap border-b-2 px-3 py-2 text-sm",
              tab === t.key ? "border-primary font-medium text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {t.label}
          </button>
        ))}
      </nav>

      <TabBody filters={filters} config={cfg} />
    </div>
  );
}

function RunBadge({ config }: { config: FinopsConfig }) {
  const run = config.last_run;
  if (!run) return <Badge tone="neutral">Awaiting first refresh</Badge>;
  return (
    <Badge tone={run.status === "ok" ? "neutral" : "destructive"} title={`Monitoring job ${run.status}`}>
      {run.status === "ok" ? <CheckCircle2 className="mr-1 h-3 w-3" /> : <AlertTriangle className="mr-1 h-3 w-3" />}
      {run.status === "ok" ? "Refreshed" : "Refresh failed"} {dateTime(run.finished_at)}
    </Badge>
  );
}

function RunProblems({ config }: { config: FinopsConfig }) {
  const isAdmin = useAuth((s) => Boolean(s.user?.is_admin));
  const run = config.last_run;
  if (!run || run.status === "ok") return null;
  return (
    <div className="rounded-md border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive">
      <div className="flex items-center gap-2 font-medium">
        <AlertTriangle className="h-3.5 w-3.5" />
        The last monitoring refresh failed; figures may be out of date.
      </div>
      {isAdmin && run.problems && run.problems.length > 0 && (
        <ul className="mt-2 list-disc space-y-1 pl-5 font-mono text-[11px]">
          {run.problems.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

function FilterBar({
  filters,
  update,
}: {
  filters: Partial<Record<FilterKey, string>>;
  update: (patch: Partial<Record<FilterKey | "tab", string | undefined>>) => void;
}) {
  const hasFilters = Object.keys(filters).length > 0;
  const options = useFinopsFilters();
  const o = options.data;
  const custom = Boolean(filters.date_from || filters.date_to);
  const activeRange = custom ? undefined : filters.range ?? "30d";
  const presetDays = PRESETS.find((p) => p.range === activeRange)?.days ?? 30;
  const select = "rounded-md border border-border bg-background px-2 py-1.5 text-xs";

  return (
    <div className="flex flex-wrap items-center gap-2">
      <div className="flex rounded-md border border-border p-0.5" role="group" aria-label="Date range">
        {PRESETS.map((p) => {
          const active = activeRange === p.range;
          return (
            <button
              key={p.range}
              type="button"
              aria-pressed={active}
              onClick={() => update({ range: p.range === "30d" ? undefined : p.range, date_from: undefined, date_to: undefined })}
              className={cn("rounded px-2.5 py-1 text-xs", active ? "bg-muted font-medium" : "text-muted-foreground hover:text-foreground")}
            >
              {p.range}
            </button>
          );
        })}
      </div>
      <input
        type="date"
        aria-label="From"
        className={select}
        value={filters.date_from ?? isoDaysAgo(presetDays - 1)}
        onChange={(e) => update({ date_from: e.target.value || undefined, range: undefined })}
      />
      <span className="text-xs text-muted-foreground">to</span>
      <input
        type="date"
        aria-label="To"
        className={select}
        value={filters.date_to ?? new Date().toISOString().slice(0, 10)}
        onChange={(e) => update({ date_to: e.target.value || undefined, range: undefined })}
      />
      <select aria-label="Project" className={select} value={filters.project ?? ""} onChange={(e) => update({ project: e.target.value })}>
        <option value="">All projects</option>
        {o?.projects.map((p) => (
          <option key={p} value={p}>
            {p}
          </option>
        ))}
      </select>
      <select aria-label="User" className={cn(select, "max-w-[14rem]")} value={filters.user ?? ""} onChange={(e) => update({ user: e.target.value })}>
        <option value="">All users</option>
        {o?.users.map((u) => (
          <option key={u} value={u}>
            {u}
          </option>
        ))}
      </select>
      <select aria-label="dbt model" className={cn(select, "max-w-[16rem]")} value={filters.model ?? ""} onChange={(e) => update({ model: e.target.value })}>
        <option value="">All dbt models</option>
        {o?.models.map((m) => (
          <option key={m} value={m}>
            {m}
          </option>
        ))}
      </select>
      {o && o.time_zones.length > 1 && (
        <select aria-label="Time zone" className={select} value={filters.time_zone ?? ""} onChange={(e) => update({ time_zone: e.target.value })}>
          <option value="">Report time zone</option>
          {o.time_zones.map((t) => (
            <option key={t.value} value={t.value}>
              {t.label}
            </option>
          ))}
        </select>
      )}
      {hasFilters && (
        <button
          type="button"
          onClick={() => update({ range: undefined, date_from: undefined, date_to: undefined, project: undefined, user: undefined, model: undefined, time_zone: undefined })}
          className="inline-flex items-center gap-1 rounded-md px-2 py-1.5 text-xs text-muted-foreground hover:text-foreground"
        >
          <RotateCcw className="h-3 w-3" />
          Reset
        </button>
      )}
    </div>
  );
}
