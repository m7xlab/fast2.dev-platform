import { useMemo, useState, type ReactNode } from "react";
import { ArrowDown, ArrowUp, BarChart3, Check, Copy, Loader2, Table2 } from "lucide-react";
import { Card, CardContent } from "@/components/Card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/Dialog";
import { cn } from "@/lib/utils";
import { bytes, dateTime, day, duration, gib, money, num, pct, type Row } from "./finops";

export const SERIES = [
  "var(--finops-1)",
  "var(--finops-2)",
  "var(--finops-3)",
  "var(--finops-4)",
  "var(--finops-5)",
];
export const OTHER = "var(--finops-other)";

export function KpiTile({
  label,
  value,
  sub,
  tone,
  loading,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  tone?: "ok" | "warning" | "alert";
  loading?: boolean;
}) {
  return (
    <Card>
      <CardContent className="space-y-1 p-4">
        <div className="text-xs font-medium text-muted-foreground">{label}</div>
        <div className="text-2xl font-semibold tabular-nums tracking-tight">
          {loading ? <span className="inline-block h-7 w-24 animate-pulse rounded bg-muted" /> : value}
        </div>
        {sub && (
          <div
            className={cn(
              "text-xs text-muted-foreground",
              tone === "alert" && "text-destructive",
              tone === "warning" && "text-warning",
            )}
          >
            {sub}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

export function ChartCard({
  title,
  hint,
  chart,
  table,
  loading,
  error,
  empty,
  className,
  actions,
}: {
  title: string;
  hint?: string;
  chart?: ReactNode;
  table: ReactNode;
  loading?: boolean;
  error?: unknown;
  empty?: boolean;
  className?: string;
  actions?: ReactNode;
}) {
  const [mode, setMode] = useState<"chart" | "table">(chart ? "chart" : "table");
  return (
    <Card className={cn("flex flex-col", className)}>
      <div className="flex items-start justify-between gap-3 px-4 pt-4">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold">{title}</h3>
          {hint && <p className="mt-0.5 text-xs text-muted-foreground">{hint}</p>}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {actions}
          {chart && (
            <div className="flex rounded-md border border-border p-0.5" role="tablist" aria-label="View">
              <IconToggle active={mode === "chart"} onClick={() => setMode("chart")} label="Chart">
                <BarChart3 className="h-3.5 w-3.5" />
              </IconToggle>
              <IconToggle active={mode === "table"} onClick={() => setMode("table")} label="Table">
                <Table2 className="h-3.5 w-3.5" />
              </IconToggle>
            </div>
          )}
        </div>
      </div>
      <CardContent className="flex-1 p-4 pt-3">
        {loading ? (
          <div className="flex h-48 items-center justify-center text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
          </div>
        ) : error ? (
          <div className="flex h-32 items-center justify-center text-center text-xs text-muted-foreground">
            {error instanceof Error ? error.message : "Could not load data"}
          </div>
        ) : empty ? (
          <div className="flex h-32 items-center justify-center text-xs text-muted-foreground">
            No data for the selected filters.
          </div>
        ) : mode === "chart" && chart ? (
          chart
        ) : (
          table
        )}
      </CardContent>
    </Card>
  );
}

function IconToggle({
  active,
  onClick,
  label,
  children,
}: {
  active: boolean;
  onClick: () => void;
  label: string;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      role="tab"
      aria-selected={active}
      aria-label={label}
      title={label}
      onClick={onClick}
      className={cn(
        "rounded p-1",
        active ? "bg-muted text-foreground" : "text-muted-foreground hover:text-foreground",
      )}
    >
      {children}
    </button>
  );
}

export type ColumnKind =
  | "text"
  | "money"
  | "number"
  | "bytes"
  | "gib"
  | "pct"
  | "date"
  | "datetime"
  | "duration"
  | "bool"
  | "query"
  | "list";

export interface Column {
  key: string;
  label: string;
  kind?: ColumnKind;
  render?: (row: Row) => ReactNode;
}

export function formatCell(value: unknown, kind: ColumnKind, currency: string | null): ReactNode {
  if (value === null || value === undefined || value === "") return <span className="text-muted-foreground">—</span>;
  switch (kind) {
    case "money":
      return money(value, currency);
    case "number":
      return num(value).toLocaleString(undefined, { maximumFractionDigits: 2 });
    case "bytes":
      return bytes(value);
    case "gib":
      return gib(value);
    case "pct":
      return pct(value, 1);
    case "date":
      return day(value);
    case "datetime":
      return dateTime(value);
    case "duration":
      return duration(value);
    case "bool":
      return value ? "Yes" : "No";
    case "list":
      return Array.isArray(value) ? value.join(", ") : String(value);
    default:
      return String(value);
  }
}

const NUMERIC: ColumnKind[] = ["money", "number", "bytes", "gib", "pct", "duration"];

export function DataTable({
  rows,
  columns,
  currency = null,
  maxHeight = 420,
}: {
  rows: Row[];
  columns: Column[];
  currency?: string | null;
  maxHeight?: number;
}) {
  const [sort, setSort] = useState<{ key: string; desc: boolean } | null>(null);
  const [query, setQuery] = useState<string | null>(null);

  const sorted = useMemo(() => {
    if (!sort) return rows;
    const col = columns.find((c) => c.key === sort.key);
    const numeric = col && NUMERIC.includes(col.kind ?? "text");
    return [...rows].sort((a, b) => {
      const av = a[sort.key];
      const bv = b[sort.key];
      const cmp = numeric ? num(av) - num(bv) : String(av ?? "").localeCompare(String(bv ?? ""));
      return sort.desc ? -cmp : cmp;
    });
  }, [rows, sort, columns]);

  if (!rows.length) {
    return <div className="py-8 text-center text-xs text-muted-foreground">No rows.</div>;
  }

  return (
    <>
      <div className="overflow-auto rounded-md border border-border" style={{ maxHeight }}>
        <table className="w-full text-xs">
          <thead className="sticky top-0 z-10 bg-card">
            <tr className="border-b border-border">
              {columns.map((c) => {
                const numeric = NUMERIC.includes(c.kind ?? "text");
                const active = sort?.key === c.key;
                return (
                  <th
                    key={c.key}
                    scope="col"
                    className={cn("whitespace-nowrap px-3 py-2 font-medium text-muted-foreground", numeric ? "text-right" : "text-left")}
                  >
                    <button
                      type="button"
                      className="inline-flex items-center gap-1 hover:text-foreground"
                      onClick={() =>
                        setSort((s) => (s?.key === c.key ? { key: c.key, desc: !s.desc } : { key: c.key, desc: numeric }))
                      }
                    >
                      {c.label}
                      {active && (sort?.desc ? <ArrowDown className="h-3 w-3" /> : <ArrowUp className="h-3 w-3" />)}
                    </button>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {sorted.map((row, i) => (
              <tr key={i} className="border-b border-border/60 last:border-0 hover:bg-muted/40">
                {columns.map((c) => {
                  const kind = c.kind ?? "text";
                  const numeric = NUMERIC.includes(kind);
                  const value = row[c.key];
                  return (
                    <td
                      key={c.key}
                      className={cn(
                        "px-3 py-1.5 align-top",
                        numeric ? "whitespace-nowrap text-right tabular-nums" : "max-w-[28rem]",
                      )}
                    >
                      {c.render ? (
                        c.render(row)
                      ) : kind === "query" && value ? (
                        <button
                          type="button"
                          onClick={() => setQuery(String(value))}
                          className="block max-w-[28rem] truncate text-left font-mono text-[11px] text-primary hover:underline"
                          title="Show full query"
                        >
                          {String(value)}
                        </button>
                      ) : (
                        <span className={cn(kind === "text" && "break-words")}>{formatCell(value, kind, currency)}</span>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <QueryDialog query={query} onClose={() => setQuery(null)} />
    </>
  );
}

function QueryDialog({ query, onClose }: { query: string | null; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <Dialog open={query !== null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle>Query</DialogTitle>
          <DialogDescription>First 4,000 characters of the SQL text.</DialogDescription>
        </DialogHeader>
        <div className="relative">
          <button
            type="button"
            className="absolute right-2 top-2 inline-flex items-center gap-1 rounded border border-border bg-card px-2 py-1 text-xs hover:bg-muted"
            onClick={() => {
              void navigator.clipboard.writeText(query ?? "");
              setCopied(true);
              setTimeout(() => setCopied(false), 1500);
            }}
          >
            {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
            {copied ? "Copied" : "Copy"}
          </button>
          <pre className="max-h-[60vh] overflow-auto whitespace-pre-wrap rounded-md border border-border bg-muted/40 p-3 pr-20 font-mono text-[11px] leading-relaxed">
            {query}
          </pre>
        </div>
      </DialogContent>
    </Dialog>
  );
}

export function Legend({ items }: { items: { label: string; color: string }[] }) {
  return (
    <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
      {items.map((it) => (
        <li key={it.label} className="inline-flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-sm" style={{ background: it.color }} />
          {it.label}
        </li>
      ))}
    </ul>
  );
}
