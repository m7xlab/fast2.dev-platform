import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { CheckCircle2, Loader2, Search } from "lucide-react";
import { Card } from "@/components/Card";
import { api } from "@/lib/api";
import { cn, formatDateRelative, formatNumber } from "@/lib/utils";
import {
  type AlertRow,
  type TestHistoryRow,
  AlertTypeBadge,
  latestTestRuns,
  normalizeModel,
  shortModel,
  testModel,
  testStatusTone,
} from "@/routes/quality/OverviewPanel";

type Kind = "all" | "anomaly" | "schema_change" | "test";

interface UnifiedAlert {
  kind: Exclude<Kind, "all">;
  model: string;
  message: string;
  value: string;
  time: string;
  severity?: string;
  testName?: string;
}

const KINDS: { id: Kind; label: string }[] = [
  { id: "all", label: "All" },
  { id: "anomaly", label: "Anomalies" },
  { id: "schema_change", label: "Schema changes" },
  { id: "test", label: "Test failures" },
];

export function AlertsPanel() {
  const { name = "" } = useParams<{ name: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const kindParam = searchParams.get("type") as Kind | null;
  const kind: Kind = kindParam && KINDS.some((k) => k.id === kindParam) ? kindParam : "all";
  const [query, setQuery] = useState("");

  const alerts = useQuery({
    queryKey: ["f2dq-alerts", name],
    queryFn: () => api.get<AlertRow[]>(`/api/f2dq/projects/${encodeURIComponent(name)}/alerts`),
    enabled: Boolean(name),
    retry: false,
    staleTime: 60_000,
  });
  const tests = useQuery({
    queryKey: ["f2dq-tests_history", name],
    queryFn: () => api.get<TestHistoryRow[]>(`/api/f2dq/projects/${encodeURIComponent(name)}/tests_history`),
    enabled: Boolean(name),
    retry: false,
    staleTime: 60_000,
  });

  const all = useMemo<UnifiedAlert[]>(() => {
    const out: UnifiedAlert[] = [];
    for (const a of Array.isArray(alerts.data) ? alerts.data : []) {
      if (a.type !== "anomaly" && a.type !== "schema_change") continue;
      out.push({
        kind: a.type,
        model: normalizeModel(a.model),
        message: a.message ?? "",
        value: a.value == null ? "" : String(a.value),
        time: a.time_window_end ?? "",
      });
    }
    const latest = latestTestRuns(Array.isArray(tests.data) ? tests.data : []);
    for (const t of latest) {
      const tone = testStatusTone(t.status);
      if (tone !== "destructive" && tone !== "warning") continue;
      out.push({
        kind: "test",
        model: testModel(t),
        message: `${t.test_name ?? "test"}${t.column_name ? ` on ${t.column_name}` : ""}${t.message ? ` — ${t.message}` : ""}`,
        value: t.failures_count == null ? "" : `${t.failures_count} rows`,
        time: t.run_at ?? "",
        severity: (t.status ?? "").toLowerCase(),
        testName: t.test_name,
      });
    }
    return out.sort((a, b) => b.time.localeCompare(a.time));
  }, [alerts.data, tests.data]);

  const counts = useMemo(() => {
    const c: Record<Kind, number> = { all: all.length, anomaly: 0, schema_change: 0, test: 0 };
    for (const a of all) c[a.kind] += 1;
    return c;
  }, [all]);

  const q = query.trim().toLowerCase();
  const rows = all.filter(
    (a) => (kind === "all" || a.kind === kind) && (!q || a.model.includes(q) || a.message.toLowerCase().includes(q)),
  );

  const setKind = (k: Kind) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (k === "all") next.delete("type");
        else next.set("type", k);
        return next;
      },
      { replace: true },
    );

  const loading = alerts.isLoading || tests.isLoading;

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-lg font-semibold tracking-tight">Alerts</h1>
        <p className="text-sm text-muted-foreground">
          Metric anomalies, schema changes and failing tests from the latest quality run.
        </p>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div className="flex flex-wrap gap-1" role="group" aria-label="Alert type">
          {KINDS.map((k) => (
            <button
              key={k.id}
              type="button"
              onClick={() => setKind(k.id)}
              aria-pressed={kind === k.id}
              className={cn(
                "inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium transition-colors",
                kind === k.id
                  ? "border-primary/40 bg-primary/10 text-primary"
                  : "border-border text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {k.label}
              <span className="tabular-nums opacity-70">{counts[k.id]}</span>
            </button>
          ))}
        </div>
        <div className="relative ml-auto w-full sm:w-64">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Filter by table or message…"
            aria-label="Filter alerts"
            className="h-8 w-full rounded-md border border-border bg-background pl-8 pr-3 text-sm outline-none placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring"
          />
        </div>
      </div>

      <Card className="overflow-hidden p-0">
        {loading ? (
          <div className="flex items-center gap-2 px-4 py-8 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading alerts…
          </div>
        ) : rows.length === 0 ? (
          <div className="flex flex-col items-center gap-2 px-4 py-12 text-center">
            <CheckCircle2 className="h-6 w-6 text-success" />
            <p className="text-sm font-medium">{all.length ? "No alerts match the filters" : "No alerts"}</p>
            <p className="text-xs text-muted-foreground">
              {all.length ? "Try another type or clear the search." : "Everything looks healthy in the current window."}
            </p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[760px] text-sm">
              <thead className="whitespace-nowrap border-b border-border bg-muted/40 text-left text-xs uppercase tracking-wide text-muted-foreground">
                <tr>
                  <th className="px-4 py-2 font-medium">Type</th>
                  <th className="px-3 py-2 font-medium">Table</th>
                  <th className="px-3 py-2 font-medium">Message</th>
                  <th className="px-3 py-2 text-right font-medium">Value</th>
                  <th className="px-4 py-2 font-medium">When</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {rows.map((a, i) => (
                  <tr key={`${a.kind}-${a.model}-${a.time}-${i}`} className="align-top hover:bg-muted/30">
                    <td className="px-4 py-2.5">
                      <AlertTypeBadge type={a.kind === "test" ? (a.severity === "warn" ? "warn" : "test") : a.kind} />
                    </td>
                    <td className="max-w-[220px] px-3 py-2.5">
                      {a.model ? (
                        <Link
                          to={`?tab=tables&model=${encodeURIComponent(a.model)}&section=${a.kind === "schema_change" ? "schema" : a.kind === "test" ? "tests" : "anomalies"}`}
                          className="block truncate font-medium hover:underline"
                          title={a.model}
                        >
                          {shortModel(a.model)}
                        </Link>
                      ) : (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </td>
                    <td className="px-3 py-2.5">
                      {a.kind === "test" && a.testName ? (
                        <Link
                          to={`?tab=tests&test=${encodeURIComponent(a.testName)}`}
                          className="line-clamp-2 break-words hover:underline"
                          title={a.message}
                        >
                          {a.message}
                        </Link>
                      ) : (
                        <span className="line-clamp-2 break-words" title={a.message}>{a.message}</span>
                      )}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono text-xs tabular-nums">
                      {formatValue(a.value)}
                    </td>
                    <td className="whitespace-nowrap px-4 py-2.5 text-xs text-muted-foreground" title={a.time}>
                      {a.time ? formatDateRelative(a.time) : "—"}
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

function formatValue(v: string): string {
  if (!v) return "—";
  const n = Number(v);
  if (Number.isFinite(n) && v.trim() !== "") return Math.abs(n) >= 1000 ? formatNumber(n) : String(Math.round(n * 100) / 100);
  return v;
}
