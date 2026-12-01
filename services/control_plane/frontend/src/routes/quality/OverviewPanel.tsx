import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import {
  Loader2, AlertTriangle, ShieldCheck, Clock, Database, FlaskConical,
  Activity, Layers, ChevronRight, CheckCircle2, XCircle, CircleAlert,
} from "lucide-react";
import { Card } from "@/components/Card";
import { Badge } from "@/components/Badge";
import { api } from "@/lib/api";
import { cn, formatDateRelative, formatDateShort, formatNumber } from "@/lib/utils";

/**
 * Project dashboard for /f2dq/:name — the landing tab.
 *
 * Built from the four engine artefacts (overview, alerts, tests_history,
 * monitored). Every artefact is optional: a missing file degrades the
 * matching card to an empty state instead of failing the whole page.
 */

export interface RawOverviewRow {
  type?: string;
  table_name?: string;
  column_name?: string | null;
  computed_on?: string;
  data?: unknown;
}

export interface AlertRow {
  type?: string;
  model?: string;
  message?: string;
  value?: string | number | null;
  time_window_end?: string;
}

export interface TestHistoryRow {
  table_name?: string | null;
  column_name?: string | null;
  test_name?: string;
  run_at?: string;
  status?: string;
  execution_time?: number | string | null;
  message?: string | null;
  failures_count?: number | string | null;
  severity?: string | null;
  compiled_sql?: string | null;
}

interface MonitoredRow {
  model?: string;
}

function asArray<T>(v: unknown): T[] {
  return Array.isArray(v) ? (v as T[]) : [];
}

export function normalizeModel(name: string | null | undefined): string {
  return String(name ?? "").replace(/["`]/g, "").toLowerCase();
}

export function shortModel(fq: string): string {
  const parts = normalizeModel(fq).split(".");
  return parts[parts.length - 1] || fq;
}

function parseData(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object") return value as Record<string, unknown>;
  if (typeof value === "string") {
    try {
      const parsed = JSON.parse(value);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }
  return {};
}

function num(v: unknown): number | null {
  if (v == null || v === "") return null;
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
}

const RELATION_RE = /[`"]([^`"]+)[`"]\.[`"]([^`"]+)[`"]\.[`"]([^`"]+)[`"]/;

/** Owning model of a test; singular tests carry no table_name, so fall back to the first relation in their SQL. */
export function testModel(t: TestHistoryRow): string {
  if (t.table_name) return normalizeModel(t.table_name);
  const m = t.compiled_sql ? RELATION_RE.exec(t.compiled_sql) : null;
  return m ? `${m[1]}.${m[2]}.${m[3]}`.toLowerCase() : "";
}

export function testKey(t: TestHistoryRow): string {
  return `${t.test_name ?? ""}|${normalizeModel(t.table_name)}|${t.column_name ?? ""}`;
}

export function latestTestRuns(rows: TestHistoryRow[]): TestHistoryRow[] {
  const latest = new Map<string, TestHistoryRow>();
  for (const r of rows) {
    const k = testKey(r);
    const prev = latest.get(k);
    if (!prev || String(r.run_at ?? "") > String(prev.run_at ?? "")) latest.set(k, r);
  }
  return Array.from(latest.values());
}

export function testStatusTone(status: string | undefined): "success" | "warning" | "destructive" | "neutral" {
  const s = (status ?? "").toLowerCase();
  if (s === "pass" || s === "success") return "success";
  if (s === "warn") return "warning";
  if (s === "fail" || s === "error") return "destructive";
  return "neutral";
}

function formatSeconds(sec: number | null): string {
  if (sec == null) return "—";
  if (sec < 60) return `${Math.round(sec)}s`;
  if (sec < 3600) return `${Math.round(sec / 60)}m`;
  if (sec < 86400) return `${(sec / 3600).toFixed(1)}h`;
  return `${(sec / 86400).toFixed(1)}d`;
}

interface TableHealth {
  model: string;
  rowCount: number | null;
  freshnessSec: number | null;
  lastComputed: string | null;
  anomalies: number;
  schemaChanges: number;
  testsFailing: number;
  testsTotal: number;
  monitored: boolean;
  metrics: number;
}

function useArtefact<T>(name: string, artefact: string) {
  return useQuery({
    queryKey: [`f2dq-${artefact}`, name],
    queryFn: () => api.get<T>(`/api/f2dq/projects/${encodeURIComponent(name)}/${artefact}`),
    enabled: Boolean(name),
    retry: false,
    staleTime: 60_000,
  });
}

export function OverviewPanel() {
  const { name = "" } = useParams<{ name: string }>();
  const overview = useArtefact<RawOverviewRow[]>(name, "overview");
  const alerts = useArtefact<AlertRow[]>(name, "alerts");
  const tests = useArtefact<TestHistoryRow[]>(name, "tests_history");
  const monitored = useArtefact<MonitoredRow[]>(name, "monitored");
  const [tableFilter, setTableFilter] = useState<"monitored" | "issues" | "all">("monitored");

  const model = useMemo(() => {
    const rows = asArray<RawOverviewRow>(overview.data);
    const alertRows = asArray<AlertRow>(alerts.data).filter((a) => a.type !== "test");
    const testRows = asArray<TestHistoryRow>(tests.data);
    const latest = latestTestRuns(testRows);

    const tables = new Map<string, TableHealth>();
    const ensure = (m: string): TableHealth => {
      let t = tables.get(m);
      if (!t) {
        t = {
          model: m, rowCount: null, freshnessSec: null, lastComputed: null,
          anomalies: 0, schemaChanges: 0, testsFailing: 0, testsTotal: 0,
          monitored: false, metrics: 0,
        };
        tables.set(m, t);
      }
      return t;
    };
    for (const m of asArray<MonitoredRow>(monitored.data)) if (m.model) ensure(normalizeModel(m.model)).monitored = true;

    const latestMetric = new Map<string, string>();
    let metricCount = 0;
    let lastComputed: string | null = null;
    for (const r of rows) {
      if (!r?.table_name) continue;
      const m = normalizeModel(r.table_name);
      const t = ensure(m);
      if (r.computed_on && (!lastComputed || r.computed_on > lastComputed)) lastComputed = r.computed_on;
      if (r.computed_on && (!t.lastComputed || r.computed_on > t.lastComputed)) t.lastComputed = r.computed_on;
      if (r.type === "metric") {
        metricCount += 1;
        t.metrics += 1;
        if (r.column_name) continue;
        const d = parseData(r.data);
        const metric = String(d.metric ?? "");
        const twe = String(d.time_window_end ?? "");
        const key = `${m}|${metric}`;
        if (metric !== "row_count" && metric !== "freshness") continue;
        if ((latestMetric.get(key) ?? "") > twe) continue;
        latestMetric.set(key, twe);
        if (metric === "row_count") t.rowCount = num(d.value);
        else t.freshnessSec = num(d.value);
      } else if (r.type === "anomaly") {
        t.anomalies += 1;
      } else if (r.type === "schema_change") {
        t.schemaChanges += 1;
      }
    }
    for (const tr of latest) {
      const m = testModel(tr);
      if (!m) continue;
      const t = ensure(m);
      t.testsTotal += 1;
      const tone = testStatusTone(tr.status);
      if (tone === "destructive" || tone === "warning") t.testsFailing += 1;
    }

    const byStatus = { pass: 0, warn: 0, fail: 0, other: 0 };
    for (const tr of latest) {
      const tone = testStatusTone(tr.status);
      if (tone === "success") byStatus.pass += 1;
      else if (tone === "warning") byStatus.warn += 1;
      else if (tone === "destructive") byStatus.fail += 1;
      else byStatus.other += 1;
    }
    const lastTestRun = testRows.reduce<string | null>(
      (acc, r) => (r.run_at && (!acc || r.run_at > acc) ? r.run_at : acc),
      null,
    );
    const failing = latest
      .filter((t) => ["destructive", "warning"].includes(testStatusTone(t.status)))
      .sort((a, b) => (testStatusTone(a.status) === "destructive" ? -1 : 1) - (testStatusTone(b.status) === "destructive" ? -1 : 1));

    const anomalyAlerts = alertRows.filter((a) => a.type === "anomaly").length;
    const schemaAlerts = alertRows.filter((a) => a.type === "schema_change").length;

    const allTables = Array.from(tables.values()).sort((a, b) => a.model.localeCompare(b.model));
    for (const t of allTables) if (t.metrics) t.monitored = true;
    return {
      openAlerts: alertRows.length + failing.length,
      tables: allTables,
      monitoredCount: allTables.filter((t) => t.monitored).length,
      metricCount,
      lastComputed,
      alertRows,
      anomalyAlerts,
      schemaAlerts,
      byStatus,
      testsTotal: latest.length,
      lastTestRun,
      failing,
    };
  }, [overview.data, alerts.data, tests.data, monitored.data]);

  if (overview.isLoading) {
    return (
      <div className="flex items-center gap-2 py-16 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" />
        Loading quality overview…
      </div>
    );
  }

  if (overview.isError && !model.tables.length) {
    return (
      <Card className="flex items-start gap-3 border-warning/40 bg-warning/5 p-5">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
        <div>
          <h2 className="text-sm font-medium">No quality data yet</h2>
          <p className="mt-1 text-sm text-muted-foreground">
            This project has not produced quality artefacts. Use <b>Run now</b> to compute metrics, or wait
            for the next scheduled run.
          </p>
        </div>
      </Card>
    );
  }

  const tableLink = (m: string, section?: string) =>
    `?tab=tables&model=${encodeURIComponent(m)}${section ? `&section=${section}` : ""}`;
  const visibleTables =
    tableFilter === "issues"
      ? model.tables.filter((t) => t.anomalies || t.schemaChanges || t.testsFailing)
      : tableFilter === "monitored"
        ? model.tables.filter((t) => t.monitored)
        : model.tables;
  const issueTables = model.tables.filter((t) => t.anomalies || t.schemaChanges || t.testsFailing).length;

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 2xl:grid-cols-6">
        <KpiTile icon={Database} label="Monitored tables" value={formatNumber(model.monitoredCount)} sub={`${formatNumber(model.metricCount)} metric points`} />
        <KpiTile
          icon={Clock}
          label="Last computed"
          value={model.lastComputed ? formatDateRelative(model.lastComputed) : "—"}
          sub={model.lastComputed ? formatDateShort(model.lastComputed) : null}
        />
        <KpiTile
          icon={Activity}
          label="Anomalies"
          value={formatNumber(model.anomalyAlerts)}
          tone={model.anomalyAlerts ? "warning" : "neutral"}
          to="?tab=alerts&type=anomaly"
        />
        <KpiTile
          icon={Layers}
          label="Schema changes"
          value={formatNumber(model.schemaAlerts)}
          tone={model.schemaAlerts ? "warning" : "neutral"}
          to="?tab=schema"
        />
        <KpiTile
          icon={FlaskConical}
          label="Tests (latest run)"
          value={model.testsTotal ? `${formatNumber(model.byStatus.pass)}/${formatNumber(model.testsTotal)}` : "—"}
          sub={model.testsTotal ? "passing" : tests.isError ? "no test history" : "no tests recorded"}
          tone={model.byStatus.fail ? "destructive" : model.byStatus.warn ? "warning" : model.testsTotal ? "success" : "neutral"}
          to="?tab=tests"
        />
        <KpiTile
          icon={Clock}
          label="Last test run"
          value={model.lastTestRun ? formatDateRelative(model.lastTestRun) : "—"}
          sub={model.lastTestRun ? formatDateShort(model.lastTestRun) : null}
        />
      </div>

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-2">
        <Card className="flex flex-col p-0">
          <SectionHeader
            icon={FlaskConical}
            title="Test health"
            right={
              model.testsTotal ? (
                <div className="flex items-center gap-1.5">
                  <Badge tone="success">{model.byStatus.pass} pass</Badge>
                  {model.byStatus.warn > 0 && <Badge tone="warning">{model.byStatus.warn} warn</Badge>}
                  {model.byStatus.fail > 0 && <Badge tone="destructive">{model.byStatus.fail} fail</Badge>}
                </div>
              ) : null
            }
          />
          {model.testsTotal > 0 && <StatusBar pass={model.byStatus.pass} warn={model.byStatus.warn} fail={model.byStatus.fail} />}
          <div className="flex-1">
            {!model.testsTotal ? (
              <EmptyLine>
                No test results recorded yet. Test history appears after the project&rsquo;s dbt tests run with
                <code className="mx-1 rounded bg-muted px-1 font-mono text-[11px]">f2dq:save_test_history</code>
                enabled.
              </EmptyLine>
            ) : model.failing.length === 0 ? (
              <EmptyLine tone="success">All {model.testsTotal} tests passed in their latest run.</EmptyLine>
            ) : (
              <ul className="divide-y divide-border">
                {model.failing.slice(0, 8).map((t) => (
                  <li key={testKey(t)}>
                    <Link
                      to={`?tab=tests&test=${encodeURIComponent(t.test_name ?? "")}`}
                      className="flex items-center gap-3 px-4 py-2.5 text-sm hover:bg-muted/40"
                    >
                      {testStatusTone(t.status) === "destructive" ? (
                        <XCircle className="h-4 w-4 shrink-0 text-destructive" />
                      ) : (
                        <CircleAlert className="h-4 w-4 shrink-0 text-warning" />
                      )}
                      <span className="min-w-0 flex-1">
                        <span className="block truncate font-medium">{t.test_name}</span>
                        <span className="block truncate text-xs text-muted-foreground">
                          {shortModel(testModel(t)) || "—"}
                          {t.column_name ? ` · ${t.column_name}` : ""}
                          {num(t.failures_count) ? ` · ${formatNumber(num(t.failures_count) ?? 0)} failing rows` : ""}
                        </span>
                      </span>
                      <span className="shrink-0 text-xs text-muted-foreground">{formatDateRelative(t.run_at ?? null)}</span>
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </div>
          {model.failing.length > 8 && (
            <FooterLink to="?tab=tests">View all {model.failing.length} failing tests</FooterLink>
          )}
        </Card>

        <Card className="flex flex-col p-0">
          <SectionHeader
            icon={AlertTriangle}
            title="Recent alerts"
            right={
              <Link to="?tab=alerts" title="Anomalies + schema changes + tests failing or warning in their latest run">
                <Badge tone={model.openAlerts ? "warning" : "neutral"}>{model.openAlerts} open</Badge>
              </Link>
            }
          />
          <div className="flex-1">
            {model.alertRows.length === 0 ? (
              <EmptyLine tone="success">No anomalies or schema changes in the current window.</EmptyLine>
            ) : (
              <ul className="divide-y divide-border">
                {model.alertRows.slice(0, 8).map((a, i) => (
                  <li key={`${a.model}-${a.time_window_end}-${i}`}>
                    <Link
                      to={tableLink(normalizeModel(a.model), a.type === "schema_change" ? "schema" : "anomalies")}
                      className="flex items-center gap-3 px-4 py-2.5 text-sm hover:bg-muted/40"
                    >
                      <AlertTypeBadge type={a.type} />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate font-medium">{shortModel(a.model ?? "")}</span>
                        <span className="block truncate text-xs text-muted-foreground" title={a.message}>{a.message}</span>
                      </span>
                      <span className="shrink-0 text-xs text-muted-foreground">{formatDateRelative(a.time_window_end ?? null)}</span>
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </div>
          {model.alertRows.length > 8 && <FooterLink to="?tab=alerts">View all {model.openAlerts} alerts</FooterLink>}
        </Card>
      </div>

      <Card className="p-0">
        <SectionHeader
          icon={Database}
          title="Tables"
          right={
            <div className="flex rounded-md border border-border p-0.5 text-xs">
              {(["monitored", "issues", "all"] as const).map((f) => (
                <button
                  key={f}
                  type="button"
                  onClick={() => setTableFilter(f)}
                  aria-pressed={tableFilter === f}
                  className={cn(
                    "rounded px-2 py-0.5",
                    tableFilter === f ? "bg-muted font-medium text-foreground" : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {f === "all" ? `All ${model.tables.length}` : f === "monitored" ? `Monitored ${model.monitoredCount}` : `With issues ${issueTables}`}
                </button>
              ))}
            </div>
          }
        />
        {visibleTables.length === 0 ? (
          <EmptyLine tone={tableFilter === "issues" ? "success" : undefined}>
            {tableFilter === "issues" ? "No table has open issues." : "No tables to show."}
          </EmptyLine>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-sm">
              <thead className="whitespace-nowrap border-y border-border bg-muted/40 text-left text-xs uppercase tracking-wide text-muted-foreground">
                <tr>
                  <th className="px-4 py-2 font-medium">Table</th>
                  <th className="px-3 py-2 text-right font-medium" title="Row count in the latest time window">Rows (window)</th>
                  <th className="px-3 py-2 text-right font-medium" title="Time since the newest record">Freshness</th>
                  <th className="px-3 py-2 text-right font-medium">Anomalies</th>
                  <th className="px-3 py-2 text-right font-medium">Schema changes</th>
                  <th className="px-3 py-2 text-right font-medium">Tests</th>
                  <th className="px-3 py-2 font-medium">Computed</th>
                  <th className="w-8" />
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {visibleTables.map((t) => (
                  <tr key={t.model} className="group hover:bg-muted/40">
                    <td className="max-w-[320px] px-4 py-2">
                      <Link to={tableLink(t.model)} className="block truncate font-medium hover:underline" title={t.model}>
                        {shortModel(t.model)}
                      </Link>
                      <span className="block truncate font-mono text-[11px] text-muted-foreground">
                        {t.model.split(".").slice(0, -1).join(".")}
                      </span>
                    </td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums">{t.rowCount == null ? "—" : formatNumber(t.rowCount)}</td>
                    <td className="px-3 py-2 text-right font-mono tabular-nums">{formatSeconds(t.freshnessSec)}</td>
                    <td className="px-3 py-2 text-right">
                      <CountCell value={t.anomalies} tone="warning" to={tableLink(t.model, "anomalies")} />
                    </td>
                    <td className="px-3 py-2 text-right">
                      <CountCell value={t.schemaChanges} tone="warning" to={tableLink(t.model, "schema")} />
                    </td>
                    <td className="px-3 py-2 text-right">
                      {t.testsTotal ? (
                        <Link to={tableLink(t.model, "tests")} className="font-mono tabular-nums hover:underline">
                          <span className={cn(t.testsFailing ? "font-semibold text-destructive" : "text-success")}>
                            {t.testsTotal - t.testsFailing}
                          </span>
                          <span className="text-muted-foreground">/{t.testsTotal}</span>
                        </Link>
                      ) : (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2 text-xs text-muted-foreground">
                      {t.lastComputed ? formatDateRelative(t.lastComputed) : "—"}
                    </td>
                    <td className="pr-3">
                      <Link to={tableLink(t.model)} aria-label={`Open ${shortModel(t.model)}`}>
                        <ChevronRight className="h-4 w-4 text-muted-foreground opacity-50 group-hover:opacity-100" />
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}

function SectionHeader({
  icon: Icon, title, right,
}: {
  icon: React.ComponentType<{ className?: string }>;
  title: string;
  right?: React.ReactNode;
}) {
  return (
    <div className="flex items-center justify-between gap-2 px-4 py-3">
      <h2 className="flex items-center gap-2 text-sm font-semibold">
        <Icon className="h-4 w-4 text-muted-foreground" />
        {title}
      </h2>
      {right}
    </div>
  );
}

function StatusBar({ pass, warn, fail }: { pass: number; warn: number; fail: number }) {
  const total = pass + warn + fail || 1;
  return (
    <div className="mx-4 mb-2 flex h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden>
      <div className="bg-success" style={{ width: `${(pass / total) * 100}%` }} />
      <div className="bg-warning" style={{ width: `${(warn / total) * 100}%` }} />
      <div className="bg-destructive" style={{ width: `${(fail / total) * 100}%` }} />
    </div>
  );
}

function EmptyLine({ children, tone }: { children: React.ReactNode; tone?: "success" }) {
  return (
    <div className="flex items-start gap-2 border-t border-border px-4 py-6 text-sm text-muted-foreground">
      {tone === "success" ? (
        <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" />
      ) : (
        <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0" />
      )}
      <span>{children}</span>
    </div>
  );
}

function FooterLink({ to, children }: { to: string; children: React.ReactNode }) {
  return (
    <Link to={to} className="flex items-center justify-end gap-1 border-t border-border px-4 py-2 text-xs font-medium text-primary hover:underline">
      {children}
      <ChevronRight className="h-3 w-3" />
    </Link>
  );
}

export function AlertTypeBadge({ type }: { type?: string }) {
  if (type === "schema_change") return <Badge tone="info" className="w-[72px] shrink-0 justify-center">schema</Badge>;
  if (type === "anomaly") return <Badge tone="warning" className="w-[72px] shrink-0 justify-center">anomaly</Badge>;
  if (type === "warn") return <Badge tone="warning" className="w-[72px] shrink-0 justify-center">warn</Badge>;
  return <Badge tone="destructive" className="w-[72px] shrink-0 justify-center">{type === "test" ? "fail" : type || "alert"}</Badge>;
}

function CountCell({ value, tone, to }: { value: number; tone: "warning" | "destructive"; to: string }) {
  if (!value) return <span className="font-mono text-muted-foreground">0</span>;
  return (
    <Link
      to={to}
      className={cn("font-mono font-semibold tabular-nums hover:underline", tone === "warning" ? "text-warning" : "text-destructive")}
    >
      {value}
    </Link>
  );
}

function KpiTile({
  icon: Icon, label, value, sub, tone = "neutral", to,
}: {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
  value: string;
  sub?: string | null;
  tone?: "neutral" | "success" | "warning" | "destructive";
  to?: string;
}) {
  const body = (
    <>
      <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <Icon className="h-3.5 w-3.5" />
        {label}
      </div>
      <div
        className={cn(
          "mt-1.5 truncate text-xl font-semibold tabular-nums",
          tone === "success" && "text-success",
          tone === "warning" && "text-warning",
          tone === "destructive" && "text-destructive",
        )}
      >
        {value}
      </div>
      {sub && <div className="mt-0.5 truncate text-xs text-muted-foreground">{sub}</div>}
    </>
  );
  const cls = "block rounded-lg border border-border bg-card p-3.5";
  return to ? (
    <Link to={to} className={cn(cls, "transition-colors hover:border-primary/40 hover:bg-muted/30")}>
      {body}
    </Link>
  ) : (
    <div className={cls}>{body}</div>
  );
}
