import { Badge } from "@/components/Badge";
import {
  bytes,
  compactMoney,
  gib,
  money,
  num,
  pct,
  signedPct,
  useFinopsSummary,
  useFinopsView,
  type FinopsConfig,
  type Filters,
  type Row,
} from "./finops";
import { CategoryBars, DailyBars, TopBars, TopNStack, TrendLines, WeeklyBars } from "./charts";
import { ChartCard, DataTable, KpiTile, type Column } from "./parts";

const EST = "USD";

interface TabProps {
  filters: Filters;
  config: FinopsConfig;
}

function useView(name: string, filters: Filters, config: FinopsConfig) {
  return useFinopsView(name, filters, name in config.views);
}

function priorityTone(p: unknown): "destructive" | "warning" | "neutral" {
  const s = String(p ?? "").toUpperCase();
  if (s === "P1" || s === "HIGH") return "destructive";
  if (s === "P2" || s === "MEDIUM") return "warning";
  return "neutral";
}

// --------------------------------------------------------------------------- overview

export function OverviewTab({ filters, config }: TabProps) {
  const summary = useFinopsSummary(filters);
  const s = summary.data;
  const invoiced = config.mode === "invoiced";
  const cur = invoiced ? s?.currency ?? null : EST;
  const spend = useView("spend_daily", filters, config);
  const trend = useView("cost_trend", filters, config);
  const weekly = useView("weekly_spend", filters, config);
  const projects = useView("project_costs", filters, config);
  const recs = useView("recommendations", filters, config);
  const w = s?.weekly;
  const spendWord = invoiced ? "Spend" : "Estimated spend";

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <KpiTile
          loading={summary.isLoading}
          label={`${spendWord} · this month`}
          value={money(s?.spend_mtd, cur)}
          sub={`Compute ${money(s?.compute_mtd, cur)} · Storage ${money(s?.storage_mtd, cur)}`}
        />
        <KpiTile
          loading={summary.isLoading}
          label="Month forecast"
          value={money(s?.month_forecast, cur)}
          sub="At the current daily rate"
        />
        {invoiced ? (
          <KpiTile
            loading={summary.isLoading}
            label="This week vs limit"
            value={money(w?.current_week_pace, cur)}
            sub={
              w
                ? `${signedPct(w.pace_vs_limit_pct)} vs limit ${money(w.weekly_limit, cur)} · ${
                    w.alert_status === "alert" ? "over limit" : w.alert_status === "warning" ? "last week over" : "within limit"
                  }`
                : "No weekly data yet"
            }
            tone={w?.alert_status}
          />
        ) : (
          <KpiTile
            loading={summary.isLoading}
            label="Query cost · period"
            value={money(s?.query_cost_period, EST)}
            sub={`${num(s?.query_count_period).toLocaleString()} queries · ${pct(s?.cache_hit_ratio)} cache hits`}
          />
        )}
        <KpiTile
          loading={summary.isLoading}
          label="Potential savings / month"
          value={money(s?.potential_savings, EST)}
          sub={`${num(s?.recommendation_count)} recommendations`}
        />
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        <ChartCard
          title={invoiced ? "Daily spend by category" : "Estimated daily spend by category"}
          hint={invoiced ? `Billing export, net of credits (${s?.time_zone ?? config.report_time_zone})` : "Query cost from job metadata plus storage forecast"}
          loading={spend.isLoading}
          error={spend.error}
          empty={!spend.data?.length}
          chart={spend.data && <CategoryBars rows={spend.data} currency={cur} />}
          table={
            <DataTable
              rows={spend.data ?? []}
              currency={cur}
              columns={[
                { key: "day", label: "Day", kind: "date" },
                { key: "cost_category", label: "Category" },
                { key: "cost", label: "Cost", kind: "money" },
              ]}
            />
          }
        />
        <ChartCard
          title="Cost trend"
          hint="Daily cost against 7- and 30-day averages (estimated)"
          loading={trend.isLoading}
          error={trend.error}
          empty={!trend.data?.length}
          chart={trend.data && <TrendLines rows={trend.data} currency={EST} />}
          table={
            <DataTable
              rows={trend.data ?? []}
              currency={EST}
              columns={[
                { key: "day", label: "Day", kind: "date" },
                { key: "daily_cost", label: "Daily", kind: "money" },
                { key: "rolling_7d_avg_cost", label: "7-day avg", kind: "money" },
                { key: "rolling_30d_avg_cost", label: "30-day avg", kind: "money" },
              ]}
            />
          }
        />
      </div>

      {invoiced && (
        <ChartCard
          title="Weekly spend"
          hint="Monday to Sunday, net of credits"
          loading={weekly.isLoading}
          error={weekly.error}
          empty={!weekly.data?.length}
          chart={weekly.data && <WeeklyBars rows={weekly.data} currency={cur} />}
          table={
            <DataTable
              rows={weekly.data ?? []}
              currency={cur}
              columns={[
                { key: "week_start", label: "Week", kind: "date" },
                { key: "total_cost", label: "Spend", kind: "money" },
                { key: "full_week_pace", label: "Pace", kind: "money" },
                { key: "weekly_limit", label: "Limit", kind: "money" },
                { key: "change_vs_prev_week_pct", label: "vs prev week", kind: "pct" },
                { key: "is_over_limit", label: "Over limit", kind: "bool" },
              ]}
            />
          }
        />
      )}

      <div className="grid gap-4 xl:grid-cols-2">
        <ChartCard
          title="Estimated cost by project"
          hint="Query cost plus storage forecast, from job and storage metadata"
          loading={projects.isLoading}
          error={projects.error}
          empty={!projects.data?.length}
          table={
            <DataTable
              rows={projects.data ?? []}
              currency={EST}
              columns={[
                { key: "project_id", label: "Project" },
                { key: "compute_cost", label: "Compute", kind: "money" },
                { key: "storage_monthly_forecast", label: "Storage / mo", kind: "money" },
                { key: "total_estimated_cost", label: "Total", kind: "money" },
                { key: "query_count", label: "Queries", kind: "number" },
                { key: "unique_users", label: "Users", kind: "number" },
                { key: "table_count", label: "Tables", kind: "number" },
              ]}
            />
          }
        />
        <ChartCard
          title="Top recommendations"
          hint="From Google Cloud Recommender"
          loading={recs.isLoading}
          error={recs.error}
          empty={!recs.data?.length}
          table={<RecommendationsTable rows={(recs.data ?? []).slice(0, 10)} />}
        />
      </div>
    </div>
  );
}

function RecommendationsTable({ rows }: { rows: Row[] }) {
  return (
    <DataTable
      rows={rows}
      currency={EST}
      columns={[
        {
          key: "priority",
          label: "Priority",
          render: (r) => <Badge tone={priorityTone(r.priority)}>{String(r.priority ?? "—")}</Badge>,
        },
        { key: "recommender_label", label: "Type" },
        { key: "description", label: "Recommendation" },
        { key: "project_id", label: "Project" },
        { key: "estimated_monthly_savings", label: "Savings / mo", kind: "money" },
      ]}
    />
  );
}

// --------------------------------------------------------------------------- compute

const JOB_COLUMNS: Column[] = [
  { key: "hour", label: "Hour", kind: "datetime" },
  { key: "user_email", label: "User" },
  { key: "query", label: "Query", kind: "query" },
  { key: "query_cost", label: "Cost", kind: "money" },
  { key: "total_time_seconds", label: "Duration", kind: "duration" },
  { key: "total_bytes_billed", label: "Billed", kind: "bytes" },
  { key: "statement_type", label: "Type" },
];

export function ComputeTab({ filters, config }: TabProps) {
  const daily = useView("compute_daily", filters, config);
  const expensive = useView("expensive_jobs", filters, config);
  const slowest = useView("slowest_jobs", filters, config);
  const repeated = useView("repeated_jobs", filters, config);
  const candidates = useView("materialization_candidates", filters, config);
  const failures = useView("job_failures", filters, config);
  const labels = useView("cost_by_label", filters, config);

  const dailyTable = (
    <DataTable
      rows={daily.data ?? []}
      currency={EST}
      columns={[
        { key: "day", label: "Day", kind: "date" },
        { key: "query_cost", label: "Query cost", kind: "money" },
        { key: "query_count", label: "Queries", kind: "number" },
        { key: "cache_hit_ratio", label: "Cache hits", kind: "pct" },
        { key: "bytes_billed", label: "Billed", kind: "bytes" },
        { key: "slot_hours", label: "Slot hours", kind: "number" },
      ]}
    />
  );

  return (
    <div className="space-y-4">
      <div className="grid gap-4 xl:grid-cols-2">
        <ChartCard
          title="Query cost per day"
          hint="Estimated from bytes billed (on-demand pricing)"
          loading={daily.isLoading}
          error={daily.error}
          empty={!daily.data?.length}
          chart={
            daily.data && (
              <DailyBars
                rows={daily.data}
                valueKey="query_cost"
                label="Query cost"
                format={(v) => money(v, EST)}
                axisFormat={(v) => compactMoney(v, EST)}
              />
            )
          }
          table={dailyTable}
        />
        <ChartCard
          title="Queries per day"
          hint="All query jobs in the warehouse region"
          loading={daily.isLoading}
          error={daily.error}
          empty={!daily.data?.length}
          chart={
            daily.data && (
              <DailyBars
                rows={daily.data}
                valueKey="query_count"
                label="Queries"
                format={(v) => num(v).toLocaleString()}
                axisFormat={(v) => new Intl.NumberFormat(undefined, { notation: "compact" }).format(num(v))}
              />
            )
          }
          table={dailyTable}
        />
      </div>
      <ChartCard
        title="Most expensive queries"
        loading={expensive.isLoading}
        error={expensive.error}
        empty={!expensive.data?.length}
        table={<DataTable rows={expensive.data ?? []} currency={EST} columns={JOB_COLUMNS} />}
      />
      <ChartCard
        title="Slowest queries"
        loading={slowest.isLoading}
        error={slowest.error}
        empty={!slowest.data?.length}
        table={<DataTable rows={slowest.data ?? []} currency={EST} columns={JOB_COLUMNS} />}
      />
      <div className="grid gap-4 xl:grid-cols-2">
        <ChartCard
          title="Most repeated queries"
          hint="Same SQL text run many times"
          loading={repeated.isLoading}
          error={repeated.error}
          empty={!repeated.data?.length}
          table={
            <DataTable
              rows={repeated.data ?? []}
              currency={EST}
              columns={[
                { key: "query", label: "Query", kind: "query" },
                { key: "query_count", label: "Runs", kind: "number" },
                { key: "total_query_cost", label: "Cost", kind: "money" },
                { key: "cache_hit_ratio", label: "Cache hits", kind: "pct" },
                { key: "top_users", label: "Top users", kind: "list" },
              ]}
            />
          }
        />
        <ChartCard
          title="Materialization candidates"
          hint="Repeated expensive queries worth turning into tables"
          loading={candidates.isLoading}
          error={candidates.error}
          empty={!candidates.data?.length}
          table={
            <DataTable
              rows={candidates.data ?? []}
              currency={EST}
              columns={[
                { key: "query", label: "Query", kind: "query" },
                { key: "query_count", label: "Runs", kind: "number" },
                { key: "total_query_cost", label: "Cost", kind: "money" },
                { key: "potential_savings_from_caching", label: "Possible saving", kind: "money" },
                { key: "materialization_recommendation", label: "Recommendation" },
              ]}
            />
          }
        />
      </div>
      <div className="grid gap-4 xl:grid-cols-2">
        <ChartCard
          title="Job failures"
          loading={failures.isLoading}
          error={failures.error}
          empty={!failures.data?.length}
          table={
            <DataTable
              rows={failures.data ?? []}
              currency={EST}
              columns={[
                { key: "error_reason", label: "Reason" },
                { key: "error_message", label: "Message" },
                { key: "error_count", label: "Count", kind: "number" },
                { key: "total_failed_cost", label: "Wasted cost", kind: "money" },
                { key: "last_occurrence", label: "Last seen", kind: "datetime" },
              ]}
            />
          }
        />
        <ChartCard
          title="Cost by job label"
          loading={labels.isLoading}
          error={labels.error}
          empty={!labels.data?.length}
          table={
            <DataTable
              rows={labels.data ?? []}
              currency={EST}
              columns={[
                { key: "label_key", label: "Label" },
                { key: "label_value", label: "Value" },
                { key: "query_cost", label: "Cost", kind: "money" },
                { key: "query_count", label: "Queries", kind: "number" },
                { key: "cache_hit_ratio", label: "Cache hits", kind: "pct" },
              ]}
            />
          }
        />
      </div>
    </div>
  );
}

// --------------------------------------------------------------------------- users

export function UsersTab({ filters, config }: TabProps) {
  const totals = useView("user_totals", filters, config);
  const daily = useView("user_daily", filters, config);
  const table = (
    <DataTable
      rows={totals.data ?? []}
      currency={EST}
      columns={[
        { key: "user_email", label: "User or service account" },
        { key: "query_cost", label: "Query cost", kind: "money" },
        { key: "query_count", label: "Queries", kind: "number" },
        { key: "avg_query_cost", label: "Avg / query", kind: "money" },
        { key: "tib_processed", label: "TiB processed", kind: "number" },
        { key: "slot_hours", label: "Slot hours", kind: "number" },
      ]}
    />
  );
  return (
    <div className="space-y-4">
      <ChartCard
        title="Top users by query cost"
        hint="Estimated from job metadata at on-demand pricing (not the invoice)"
        loading={totals.isLoading}
        error={totals.error}
        empty={!totals.data?.length}
        chart={totals.data && <TopBars rows={totals.data} labelKey="user_email" valueKey="query_cost" currency={EST} />}
        table={table}
      />
      <ChartCard
        title="Daily query cost by user"
        hint="Top 5 users; everyone else grouped as Other"
        loading={daily.isLoading}
        error={daily.error}
        empty={!daily.data?.length}
        chart={daily.data && <TopNStack rows={daily.data} entityKey="user_email" valueKey="query_cost" currency={EST} />}
        table={
          <DataTable
            rows={daily.data ?? []}
            currency={EST}
            columns={[
              { key: "day", label: "Day", kind: "date" },
              { key: "user_email", label: "User" },
              { key: "query_cost", label: "Cost", kind: "money" },
              { key: "query_count", label: "Queries", kind: "number" },
            ]}
          />
        }
      />
    </div>
  );
}

// --------------------------------------------------------------------------- dbt

export function DbtTab({ filters, config }: TabProps) {
  const totals = useView("model_totals", filters, config);
  const daily = useView("model_daily", filters, config);
  const health = useView("model_health", filters, config);
  return (
    <div className="space-y-4">
      <ChartCard
        title="Most expensive dbt models"
        hint="Query cost of runs labelled by dbt (estimated)"
        loading={totals.isLoading}
        error={totals.error}
        empty={!totals.data?.length}
        chart={totals.data && <TopBars rows={totals.data} labelKey="dbt_model_name" valueKey="query_cost" currency={EST} />}
        table={
          <DataTable
            rows={totals.data ?? []}
            currency={EST}
            columns={[
              { key: "dbt_model_name", label: "Model" },
              { key: "dbt_project", label: "Project" },
              { key: "query_cost", label: "Cost", kind: "money" },
              { key: "run_count", label: "Runs", kind: "number" },
              { key: "cost_per_run", label: "Cost / run", kind: "money" },
              { key: "avg_duration_seconds", label: "Avg duration", kind: "duration" },
              { key: "tib_billed", label: "TiB billed", kind: "number" },
            ]}
          />
        }
      />
      <ChartCard
        title="Daily dbt cost"
        hint="Top 5 models; the rest grouped as Other"
        loading={daily.isLoading}
        error={daily.error}
        empty={!daily.data?.length}
        chart={daily.data && <TopNStack rows={daily.data} entityKey="dbt_model_name" valueKey="query_cost" currency={EST} />}
        table={
          <DataTable
            rows={daily.data ?? []}
            currency={EST}
            columns={[
              { key: "day", label: "Day", kind: "date" },
              { key: "dbt_model_name", label: "Model" },
              { key: "query_cost", label: "Cost", kind: "money" },
              { key: "run_count", label: "Runs", kind: "number" },
            ]}
          />
        }
      />
      <ChartCard
        title="Model health"
        hint="Failures and slow runs"
        loading={health.isLoading}
        error={health.error}
        empty={!health.data?.length}
        table={
          <DataTable
            rows={health.data ?? []}
            currency={EST}
            columns={[
              { key: "dbt_model_name", label: "Model" },
              { key: "runs", label: "Runs", kind: "number" },
              { key: "failed_runs", label: "Failed", kind: "number" },
              { key: "failure_rate", label: "Failure rate", kind: "pct" },
              { key: "p90_duration_seconds", label: "p90 duration", kind: "duration" },
              { key: "max_duration_seconds", label: "Max duration", kind: "duration" },
              { key: "cache_hit_ratio", label: "Cache hits", kind: "pct" },
            ]}
          />
        }
      />
    </div>
  );
}

// --------------------------------------------------------------------------- storage

const TABLE_COLUMNS: Column[] = [
  { key: "dataset_id", label: "Dataset" },
  { key: "table_id", label: "Table" },
  { key: "total_logical_bytes", label: "Logical", kind: "bytes" },
  { key: "total_physical_bytes", label: "Physical", kind: "bytes" },
  { key: "total_rows", label: "Rows", kind: "number" },
  { key: "logical_cost_monthly_forecast", label: "Logical / mo", kind: "money" },
  { key: "physical_cost_monthly_forecast", label: "Physical / mo", kind: "money" },
  { key: "storage_last_modified_time", label: "Last modified", kind: "datetime" },
];

export function StorageTab({ filters, config }: TabProps) {
  const summary = useFinopsSummary(filters);
  const datasets = useView("storage_by_dataset", filters, config);
  const expensive = useView("expensive_tables", filters, config);
  const unused = useView("unused_tables", filters, config);
  const writeOnly = useView("write_only_tables", filters, config);
  const chartRows = (datasets.data ?? []).map((r) => ({
    ...r,
    cost: Math.min(num(r.logical_cost_monthly_forecast), num(r.physical_cost_monthly_forecast)),
  }));
  const s = summary.data;
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <KpiTile loading={summary.isLoading} label="Storage forecast / month" value={money(s?.storage_monthly_forecast, EST)} sub="Cheaper billing model per dataset" />
        <KpiTile loading={summary.isLoading} label="Logical size" value={gib(s?.logical_gib)} />
        <KpiTile loading={summary.isLoading} label="Physical size" value={gib(s?.physical_gib)} sub="Compressed, incl. time travel" />
        <KpiTile loading={summary.isLoading} label="Datasets" value={num(s?.dataset_count).toLocaleString()} />
      </div>
      <ChartCard
        title="Storage cost by dataset"
        hint="Monthly forecast under the cheaper billing model"
        loading={datasets.isLoading}
        error={datasets.error}
        empty={!datasets.data?.length}
        chart={datasets.data && <TopBars rows={chartRows} labelKey="dataset_id" valueKey="cost" currency={EST} top={12} />}
        table={
          <DataTable
            rows={datasets.data ?? []}
            currency={EST}
            columns={[
              { key: "project_id", label: "Project" },
              { key: "dataset_id", label: "Dataset" },
              { key: "logical_gib", label: "Logical", kind: "gib" },
              { key: "physical_gib", label: "Physical", kind: "gib" },
              { key: "logical_cost_monthly_forecast", label: "Logical / mo", kind: "money" },
              { key: "physical_cost_monthly_forecast", label: "Physical / mo", kind: "money" },
              {
                key: "prefer_physical_pricing_model",
                label: "Cheaper model",
                render: (r) => (r.prefer_physical_pricing_model ? "Physical" : "Logical"),
              },
            ]}
          />
        }
      />
      <ChartCard title="Most expensive tables" loading={expensive.isLoading} error={expensive.error} empty={!expensive.data?.length} table={<DataTable rows={expensive.data ?? []} currency={EST} columns={TABLE_COLUMNS} />} />
      <div className="grid gap-4 xl:grid-cols-2">
        <ChartCard title="Unused tables" hint="Not read recently" loading={unused.isLoading} error={unused.error} empty={!unused.data?.length} table={<DataTable rows={unused.data ?? []} currency={EST} columns={TABLE_COLUMNS} />} />
        <ChartCard
          title="Write-only tables"
          hint="Written but never read"
          loading={writeOnly.isLoading}
          error={writeOnly.error}
          empty={!writeOnly.data?.length}
          table={
            <DataTable
              rows={writeOnly.data ?? []}
              currency={EST}
              columns={[
                { key: "dataset_id", label: "Dataset" },
                { key: "table_id", label: "Table" },
                { key: "days_since_last_write", label: "Days since write", kind: "number" },
                { key: "last_read_date", label: "Last read", kind: "datetime" },
                { key: "total_logical_bytes", label: "Size", kind: "bytes" },
                { key: "cost_monthly_forecast", label: "Cost / mo", kind: "money" },
              ]}
            />
          }
        />
      </div>
    </div>
  );
}

// --------------------------------------------------------------------------- savings

export function SavingsTab({ filters, config }: TabProps) {
  const summary = useFinopsSummary(filters);
  const recs = useView("recommendations", filters, config);
  const datasets = useView("dataset_savings", filters, config);
  const tables = useView("table_savings", filters, config);
  const s = summary.data;
  const storageSavings = (datasets.data ?? []).reduce((acc, r) => acc + num(r.potential_savings), 0);
  const recSavings = (recs.data ?? []).reduce((acc, r) => acc + num(r.estimated_monthly_savings), 0);
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-3">
        <KpiTile loading={summary.isLoading} label="Potential savings / month" value={money(s?.potential_savings, EST)} />
        <KpiTile loading={datasets.isLoading} label="Storage billing model" value={money(storageSavings, EST)} sub="Switching datasets to the cheaper model" />
        <KpiTile loading={recs.isLoading} label="Recommendations" value={money(recSavings, EST)} sub={`${(recs.data ?? []).length} open`} />
      </div>
      <ChartCard title="Recommendations" hint="Google Cloud Recommender, ranked by priority" loading={recs.isLoading} error={recs.error} empty={!recs.data?.length} table={<RecommendationsTable rows={recs.data ?? []} />} />
      <div className="grid gap-4 xl:grid-cols-2">
        <ChartCard
          title="Datasets: storage billing savings"
          loading={datasets.isLoading}
          error={datasets.error}
          empty={!datasets.data?.length}
          table={
            <DataTable
              rows={datasets.data ?? []}
              currency={EST}
              columns={[
                { key: "dataset_id", label: "Dataset" },
                { key: "storage_billing_model", label: "Current" },
                { key: "optimal_storage_billing_model", label: "Cheaper" },
                { key: "potential_savings", label: "Savings / mo", kind: "money" },
              ]}
            />
          }
        />
        <ChartCard
          title="Tables: storage billing savings"
          loading={tables.isLoading}
          error={tables.error}
          empty={!tables.data?.length}
          table={
            <DataTable
              rows={tables.data ?? []}
              currency={EST}
              columns={[
                { key: "dataset_id", label: "Dataset" },
                { key: "table_id", label: "Table" },
                { key: "optimal_storage_billing_model", label: "Cheaper" },
                { key: "potential_savings", label: "Savings / mo", kind: "money" },
              ]}
            />
          }
        />
      </div>
    </div>
  );
}

export { bytes };
