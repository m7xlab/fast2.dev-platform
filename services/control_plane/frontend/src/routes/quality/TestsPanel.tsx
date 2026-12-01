import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { CheckCircle2, Loader2, Search, X, FlaskConical } from "lucide-react";
import { Badge } from "@/components/Badge";
import { Card } from "@/components/Card";
import { api } from "@/lib/api";
import { cn, formatDateRelative, formatNumber } from "@/lib/utils";
import {
  type TestHistoryRow,
  normalizeModel,
  shortModel,
  testKey,
  testModel,
  testStatusTone,
} from "@/routes/quality/OverviewPanel";

type StatusFilter = "all" | "failing" | "pass";

interface TestSummary {
  key: string;
  name: string;
  model: string;
  column: string;
  runs: TestHistoryRow[];
  latest: TestHistoryRow;
}

const DOT: Record<string, string> = {
  success: "bg-success",
  warning: "bg-warning",
  destructive: "bg-destructive",
  neutral: "bg-muted-foreground/40",
};

function formatDateTime(v: string): string {
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return v;
  return d.toLocaleString(undefined, { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function num(v: unknown): number | null {
  if (v == null || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function formatDuration(v: unknown): string {
  const n = num(v);
  if (n == null) return "—";
  if (n < 10) return `${n.toFixed(2)} s`;
  if (n < 600) return `${n.toFixed(1)} s`;
  return `${Math.round(n / 60)} min`;
}

export function TestStatusBadge({ status }: { status?: string }) {
  return (
    <Badge tone={testStatusTone(status)} className="shrink-0 capitalize">
      {(status ?? "unknown").toLowerCase()}
    </Badge>
  );
}

export function TestsPanel({ modelName, embedded = false }: { modelName?: string | null; embedded?: boolean }) {
  const { name = "" } = useParams<{ name: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<StatusFilter>("all");
  const selected = searchParams.get("test");

  const tests = useQuery({
    queryKey: ["f2dq-tests_history", name],
    queryFn: () => api.get<TestHistoryRow[]>(`/api/f2dq/projects/${encodeURIComponent(name)}/tests_history`),
    enabled: Boolean(name),
    retry: false,
    staleTime: 60_000,
  });

  const summaries = useMemo<TestSummary[]>(() => {
    const rows = Array.isArray(tests.data) ? tests.data : [];
    const wanted = modelName ? normalizeModel(modelName) : null;
    const groups = new Map<string, TestHistoryRow[]>();
    for (const r of rows) {
      if (wanted && testModel(r) !== wanted) continue;
      const k = testKey(r);
      const list = groups.get(k);
      if (list) list.push(r);
      else groups.set(k, [r]);
    }
    const out: TestSummary[] = [];
    for (const [k, runs] of groups) {
      runs.sort((a, b) => String(b.run_at ?? "").localeCompare(String(a.run_at ?? "")));
      const latest = runs[0];
      out.push({
        key: k,
        name: latest.test_name ?? "",
        model: testModel(latest),
        column: latest.column_name ?? "",
        runs,
        latest,
      });
    }
    const rank = (s: TestSummary) => {
      const t = testStatusTone(s.latest.status);
      return t === "destructive" ? 0 : t === "warning" ? 1 : t === "neutral" ? 2 : 3;
    };
    return out.sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
  }, [tests.data, modelName]);

  const counts = useMemo(() => {
    let failing = 0;
    for (const s of summaries) {
      const t = testStatusTone(s.latest.status);
      if (t === "destructive" || t === "warning") failing += 1;
    }
    return { all: summaries.length, failing, pass: summaries.length - failing };
  }, [summaries]);

  const q = query.trim().toLowerCase();
  const visible = summaries.filter((s) => {
    const t = testStatusTone(s.latest.status);
    if (status === "failing" && t !== "destructive" && t !== "warning") return false;
    if (status === "pass" && t !== "success") return false;
    if (!q) return true;
    return s.name.toLowerCase().includes(q) || s.model.includes(q) || s.column.toLowerCase().includes(q);
  });

  const selectedSummary = selected ? summaries.find((s) => s.name === selected || s.key === selected) ?? null : null;

  const select = (key: string | null) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (key) next.set("test", key);
        else next.delete("test");
        return next;
      },
      { replace: true },
    );

  return (
    <div className="space-y-4">
      {!embedded && (
        <div>
          <h1 className="text-lg font-semibold tracking-tight">Tests</h1>
          <p className="text-sm text-muted-foreground">
            Latest result of every dbt test, with run history. Click a test for details.
          </p>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <div className="flex gap-1" role="group" aria-label="Status">
          {([
            ["all", "All"],
            ["failing", "Failing"],
            ["pass", "Passing"],
          ] as const).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setStatus(id)}
              aria-pressed={status === id}
              className={cn(
                "inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors",
                status === id
                  ? "border-primary/40 bg-primary/10 text-primary"
                  : "border-border text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {label}
              <span className="tabular-nums opacity-70">{counts[id]}</span>
            </button>
          ))}
        </div>
        <div className="relative ml-auto w-full sm:w-64">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter tests, models, columns…"
            aria-label="Filter tests"
            className="h-8 w-full rounded-md border border-border bg-background pl-8 pr-3 text-sm outline-none placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring"
          />
        </div>
      </div>

      <Card className="overflow-hidden p-0">
        {tests.isLoading ? (
          <div className="flex items-center gap-2 px-4 py-8 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading test history…
          </div>
        ) : summaries.length === 0 ? (
          <div className="flex flex-col items-center gap-2 px-4 py-12 text-center">
            <FlaskConical className="h-6 w-6 text-muted-foreground" />
            <p className="text-sm font-medium">{modelName ? "No tests recorded for this model" : "No test history yet"}</p>
            <p className="max-w-md text-xs text-muted-foreground">
              Test results are recorded when the project&rsquo;s dbt tests run with
              <code className="mx-1 rounded bg-muted px-1 font-mono">f2dq:save_test_history: true</code>
              (scheduled pipeline or Run now).
            </p>
          </div>
        ) : visible.length === 0 ? (
          <div className="flex flex-col items-center gap-2 px-4 py-10 text-center">
            <CheckCircle2 className="h-6 w-6 text-success" />
            <p className="text-sm text-muted-foreground">No tests match the filters.</p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[680px] table-fixed text-sm">
              <thead className="whitespace-nowrap border-b border-border bg-muted/40 text-left text-xs uppercase tracking-wide text-muted-foreground">
                <tr>
                  <th className="px-4 py-2 font-medium">Test</th>
                  {!modelName && <th className="w-[22%] px-3 py-2 font-medium">Model</th>}
                  <th className="w-[76px] px-3 py-2 font-medium">Status</th>
                  <th className="w-[76px] px-3 py-2 text-right font-medium" title="Failing rows in the latest run">Failures</th>
                  <th className="w-[72px] px-3 py-2 text-right font-medium" title="Execution time of the latest run">Time</th>
                  <th className="hidden w-[120px] px-3 py-2 font-medium xl:table-cell">History</th>
                  <th className="w-[96px] px-4 py-2 font-medium">Last run</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {visible.map((s) => (
                  <tr
                    key={s.key}
                    onClick={() => select(s.key)}
                    className={cn(
                      "cursor-pointer hover:bg-muted/40",
                      selectedSummary?.key === s.key && "bg-primary/5",
                    )}
                  >
                    <td className="px-4 py-2.5">
                      <span className="block truncate font-medium" title={s.name}>{s.name}</span>
                      {s.column && <span className="block truncate font-mono text-[11px] text-muted-foreground">{s.column}</span>}
                    </td>
                    {!modelName && (
                      <td className="px-3 py-2.5">
                        {s.model ? (
                          <Link
                            to={`?tab=tables&model=${encodeURIComponent(s.model)}&section=tests`}
                            onClick={(e) => e.stopPropagation()}
                            className="block truncate hover:underline"
                            title={s.model}
                          >
                            {shortModel(s.model)}
                          </Link>
                        ) : (
                          <span className="text-muted-foreground">—</span>
                        )}
                      </td>
                    )}
                    <td className="px-3 py-2.5"><TestStatusBadge status={s.latest.status} /></td>
                    <td className="px-3 py-2.5 text-right font-mono tabular-nums">
                      {num(s.latest.failures_count) ? formatNumber(num(s.latest.failures_count) ?? 0) : <span className="text-muted-foreground">0</span>}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono text-xs tabular-nums">{formatDuration(s.latest.execution_time)}</td>
                    <td className="hidden px-3 py-2.5 xl:table-cell"><RunDots runs={s.runs} /></td>
                    <td className="truncate whitespace-nowrap px-4 py-2.5 text-xs text-muted-foreground" title={s.latest.run_at}>
                      {formatDateRelative(s.latest.run_at ?? null)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {selectedSummary && <TestDrawer summary={selectedSummary} onClose={() => select(null)} />}
    </div>
  );
}

function RunDots({ runs }: { runs: TestHistoryRow[] }) {
  const recent = runs.slice(0, 14).reverse();
  return (
    <div className="flex items-center gap-0.5" aria-label={`${runs.length} runs`}>
      {recent.map((r, i) => (
        <span
          key={`${r.run_at}-${i}`}
          className={cn("h-3 w-1.5 rounded-sm", DOT[testStatusTone(r.status)])}
          title={`${r.status} · ${r.run_at}`}
        />
      ))}
      {runs.length > 14 && <span className="ml-1 text-[10px] text-muted-foreground">+{runs.length - 14}</span>}
    </div>
  );
}

function TestDrawer({ summary, onClose }: { summary: TestSummary; onClose: () => void }) {
  const l = summary.latest;
  const failuresJson = useMemo(() => {
    const raw = (l as { failures_json?: unknown }).failures_json;
    if (!raw) return null;
    try {
      const v = typeof raw === "string" ? JSON.parse(raw) : raw;
      return Array.isArray(v) ? (v as Record<string, unknown>[]) : null;
    } catch {
      return null;
    }
  }, [l]);
  const compiled = (l as { compiled_sql?: string }).compiled_sql;
  const failuresTable = (l as { failures_table?: string | null }).failures_table;

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/40" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={`Test ${summary.name}`}
        className="flex h-full w-full max-w-2xl flex-col overflow-hidden border-l border-border bg-card text-card-foreground shadow-2xl"
        onKeyDown={(e) => e.key === "Escape" && onClose()}
      >
        <header className="flex items-start justify-between gap-3 border-b border-border px-5 py-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <TestStatusBadge status={l.status} />
              <h2 className="truncate text-base font-semibold" title={summary.name}>{summary.name}</h2>
            </div>
            <p className="mt-1 truncate text-xs text-muted-foreground">
              {summary.model ? shortModel(summary.model) : "no model"}
              {summary.column ? ` · ${summary.column}` : ""}
              {l.severity ? ` · severity ${l.severity}` : ""}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            autoFocus
            className="rounded-md p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
            aria-label="Close"
          >
            <X className="h-4 w-4" />
          </button>
        </header>
        <div className="flex-1 space-y-5 overflow-y-auto px-5 py-4">
          <dl className="grid grid-cols-3 gap-3 text-sm">
            <Stat label="Last run" value={formatDateRelative(l.run_at ?? null)} sub={l.run_at ? formatDateTime(l.run_at) : undefined} />
            <Stat label="Failing rows" value={formatNumber(num(l.failures_count) ?? 0)} />
            <Stat label="Duration" value={formatDuration(l.execution_time)} />
          </dl>

          {l.message && (
            <section>
              <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">Message</h3>
              <p className="rounded-md border border-border bg-muted/30 px-3 py-2 font-mono text-xs">{l.message}</p>
            </section>
          )}

          {failuresJson && failuresJson.length > 0 && (
            <section>
              <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                Failing rows (sample)
              </h3>
              <div className="overflow-x-auto rounded-md border border-border">
                <table className="w-full text-xs">
                  <thead className="bg-muted/40 text-left">
                    <tr>
                      {Object.keys(failuresJson[0]).map((k) => (
                        <th key={k} className="px-2 py-1.5 font-medium">{k}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border font-mono">
                    {failuresJson.slice(0, 20).map((row, i) => (
                      <tr key={i}>
                        {Object.keys(failuresJson[0]).map((k) => (
                          <td key={k} className="max-w-[200px] truncate px-2 py-1">{String(row[k] ?? "")}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
          {failuresTable && (
            <p className="text-xs text-muted-foreground">
              Full failures stored in <code className="font-mono">{failuresTable}</code>
            </p>
          )}

          <section>
            <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              Run history ({summary.runs.length})
            </h3>
            <div className="overflow-hidden rounded-md border border-border">
              <table className="w-full text-xs">
                <thead className="bg-muted/40 text-left">
                  <tr>
                    <th className="px-3 py-1.5 font-medium">Run at</th>
                    <th className="px-3 py-1.5 font-medium">Status</th>
                    <th className="px-3 py-1.5 text-right font-medium">Failures</th>
                    <th className="px-3 py-1.5 text-right font-medium">Time</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {summary.runs.slice(0, 50).map((r, i) => (
                    <tr key={`${r.run_at}-${i}`}>
                      <td className="px-3 py-1.5 font-mono">{r.run_at ? formatDateTime(r.run_at) : "—"}</td>
                      <td className="px-3 py-1.5"><TestStatusBadge status={r.status} /></td>
                      <td className="px-3 py-1.5 text-right font-mono">{formatNumber(num(r.failures_count) ?? 0)}</td>
                      <td className="px-3 py-1.5 text-right font-mono">{formatDuration(r.execution_time)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          {compiled && (
            <section>
              <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-muted-foreground">Compiled SQL</h3>
              <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-muted/30 p-3 font-mono text-xs leading-relaxed">
                {compiled.trim()}
              </pre>
            </section>
          )}
        </div>
      </aside>
    </div>
  );
}

function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="rounded-md border border-border p-2.5">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="mt-0.5 font-semibold tabular-nums">{value}</dd>
      {sub && <dd className="truncate text-[11px] text-muted-foreground">{sub}</dd>}
    </div>
  );
}
