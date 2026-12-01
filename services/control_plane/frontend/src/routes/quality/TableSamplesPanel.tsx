import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Loader2, AlertTriangle, TableProperties,
  ChevronLeft, ChevronRight, Search, X,
} from "lucide-react";
import { useParams } from "react-router-dom";
import { Card } from "@/components/Card";
import { Badge } from "@/components/Badge";
import { api } from "@/lib/api";
import {
  formatDateRelative,
  formatDateShort,
} from "@/lib/utils";

/**
 * Table-samples panel for /f2dq/:name.
 *
 * Reads ``/api/f2dq/projects/{name}/samples`` (the engine's
 * ``table_samples.json`` artefact) and renders one card per captured
 * sample.
 *
 * The sample schema is NOT uniform: the demo project's tables
 * carry between 3 and 22 columns, and the previous renderer hard-sliced
 * every table to its first 6 columns and 5 rows. Each card now shows the
 * table's REAL column set (union of the sampled rows' keys) with row
 * pagination, and the panel adds:
 *   - **search** across table names and every cell value, with the
 *     matching cells highlighted and non-matching rows filtered out;
 *   - **pagination** over the cards themselves.
 * That is the substrate for the planned PII / GDPR column scan — a
 * search that understands cell values is the same traversal that
 * detector will need.
 *
 * Empty state: "No table samples generated".
 */

/** Rows shown per sample card before the "show all" toggle. */
const ROWS_PER_CARD = 5;
/** Sample cards shown per page. */
const CARDS_PER_PAGE = 10;

export function TableSamplesPanel() {
  const { name = "" } = useParams<{ name: string }>();
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);

  const samples = useQuery({
    queryKey: ["f2dq-samples", name],
    queryFn: () =>
      api.get<SamplesPayload | RawSampleEntry[]>(
        `/api/f2dq/projects/${encodeURIComponent(name)}/samples`,
      ),
    enabled: Boolean(name),
  });

  const allCards = useMemo(
    () => (samples.data ? extractSampleCards(samples.data) : []),
    [samples.data],
  );

  const { cards, matchCount } = useMemo(
    () => filterCards(allCards, query),
    [allCards, query],
  );

  const pageCount = Math.max(1, Math.ceil(cards.length / CARDS_PER_PAGE));
  const safePage = Math.min(page, pageCount - 1);
  const pageCards = cards.slice(
    safePage * CARDS_PER_PAGE,
    (safePage + 1) * CARDS_PER_PAGE,
  );

  if (samples.isLoading) {
    return (
      <Card className="p-6">
        <PanelHeader />
        <div className="mt-4 flex items-center gap-2 text-xs text-muted-foreground">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          Loading samples…
        </div>
      </Card>
    );
  }

  if (samples.isError) {
    return (
      <Card className="p-6">
        <PanelHeader />
        <div className="mt-4 flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/5 p-3 text-xs text-destructive">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>
            Couldn&rsquo;t load <code className="font-mono">table_samples.json</code>.
            Run a regen to populate.
          </span>
        </div>
      </Card>
    );
  }

  if (samples.data && !Array.isArray(samples.data) && samples.data.disabled) {
    return (
      <Card className="p-6">
        <PanelHeader right={<Badge tone="neutral">off</Badge>} />
        <div className="mt-4 rounded-md border border-dashed border-border bg-card/40 px-4 py-6 text-center text-xs text-muted-foreground">
          Disabled by Administrator
        </div>
      </Card>
    );
  }

  return (
    <Card className="p-6">
      <PanelHeader
        right={
          allCards.length > 0 ? (
            <Badge tone="info">{allCards.length} sample(s)</Badge>
          ) : (
            <Badge tone="neutral">empty</Badge>
          )
        }
      />

      {allCards.length === 0 ? (
        <div className="mt-4 rounded-md border border-dashed border-border bg-card/40 px-4 py-6 text-center text-xs text-muted-foreground">
          No table samples generated.
        </div>
      ) : (
        <>
          <div className="mt-4 flex flex-wrap items-center gap-2">
            <div className="relative min-w-0 flex-1 sm:max-w-md">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <input
                type="search"
                value={query}
                onChange={(e) => {
                  setQuery(e.target.value);
                  setPage(0);
                }}
                placeholder="Search table names and cell values…"
                aria-label="Search table samples"
                className="w-full rounded-md border border-border bg-background/40 py-1.5 pl-8 pr-8 font-mono text-xs text-foreground placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-primary"
              />
              {query && (
                <button
                  type="button"
                  onClick={() => {
                    setQuery("");
                    setPage(0);
                  }}
                  aria-label="Clear search"
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
            <p className="text-[10px] text-muted-foreground">
              {query ? (
                <>
                  {cards.length} of {allCards.length} tables · {matchCount}{" "}
                  matching row(s)
                </>
              ) : (
                <>
                  {allCards.length} tables ·{" "}
                  {allCards.reduce((n, c) => n + c.rows.length, 0)} sampled rows
                </>
              )}
            </p>
          </div>

          {cards.length === 0 ? (
            <p className="mt-4 rounded-md border border-dashed border-border bg-card/40 px-4 py-6 text-center text-xs text-muted-foreground">
              No sample matches <span className="font-mono">{query}</span>.
            </p>
          ) : (
            <div className="mt-4 space-y-3">
              {pageCards.map((c) => (
                <SampleCard key={c.fqtn} card={c} query={query} />
              ))}
            </div>
          )}

          {cards.length > CARDS_PER_PAGE && (
            <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-[10px] text-muted-foreground">
              <p>
                Showing {safePage * CARDS_PER_PAGE + 1}–
                {Math.min((safePage + 1) * CARDS_PER_PAGE, cards.length)} of{" "}
                {cards.length} tables.
              </p>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => setPage(safePage - 1)}
                  disabled={safePage === 0}
                  className="inline-flex items-center gap-1 rounded-md border border-border bg-card px-2 py-1 font-medium text-foreground hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <ChevronLeft className="h-3 w-3" />
                  Previous
                </button>
                <span className="font-mono tabular-nums">
                  Page {safePage + 1} / {pageCount}
                </span>
                <button
                  type="button"
                  onClick={() => setPage(safePage + 1)}
                  disabled={safePage >= pageCount - 1}
                  className="inline-flex items-center gap-1 rounded-md border border-border bg-card px-2 py-1 font-medium text-foreground hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50"
                >
                  Next
                  <ChevronRight className="h-3 w-3" />
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </Card>
  );
}

function SampleCard({ card, query }: { card: SampleCardData; query: string }) {
  const [showAll, setShowAll] = useState(false);
  const q = query.trim().toLowerCase();
  // A column-name hit is itself a reason to show the table (that is the
  // PII lookup), and in that case every row is relevant — don't blank
  // the card just because no CELL contains the query.
  const columnHit = q
    ? card.columns.some((col) => col.toLowerCase().includes(q))
    : false;
  const matchedRows = q
    ? card.rows.filter((r) => rowMatches(r, card.columns, q))
    : card.rows;
  // Narrow to matching rows only when the query actually hit cell values.
  // A column-name or table-name hit keeps every row visible.
  const visibleRows = q && matchedRows.length > 0 ? matchedRows : card.rows;
  const shownRows = showAll ? visibleRows : visibleRows.slice(0, ROWS_PER_CARD);

  return (
    <div className="rounded-md border border-border bg-card/40 p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="font-mono text-xs text-foreground">
            <span className="text-muted-foreground">
              {card.schema ? `${card.schema}.` : ""}
            </span>
            {card.table}
          </p>
          {card.database && (
            <p className="mt-0.5 truncate text-[10px] text-muted-foreground">
              {card.database}
            </p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          <Badge tone="neutral">{card.columns.length} cols</Badge>
          <Badge tone="info">{card.rows.length} rows</Badge>
          {card.method && <Badge tone="neutral">{card.method}</Badge>}
        </div>
      </div>

      <dl className="mt-2 grid grid-cols-2 gap-2 text-[10px] text-muted-foreground md:grid-cols-4">
        <div>
          <dt className="uppercase tracking-wide">Sampled</dt>
          <dd className="font-mono tabular-nums text-foreground">
            {card.sampleTime ? formatDateRelative(card.sampleTime) : "—"}
          </dd>
        </div>
        {card.sampleTime && (
          <div>
            <dt className="uppercase tracking-wide">Date</dt>
            <dd className="font-mono text-foreground">
              {formatDateShort(card.sampleTime)}
            </dd>
          </div>
        )}
        {card.fqtn && (
          <div className="col-span-2">
            <dt className="uppercase tracking-wide">FQTN</dt>
            <dd className="truncate font-mono text-foreground">
              {card.fqtn}
            </dd>
          </div>
        )}
      </dl>

      {card.columns.length > 0 && (
        <div className="mt-3 overflow-x-auto rounded-md border border-border bg-background/40">
          <table className="w-full text-[10px]">
            <thead className="bg-muted/30 text-muted-foreground">
              <tr>
                {card.columns.map((h) => (
                  <th
                    key={h}
                    className="whitespace-nowrap px-2 py-1.5 text-left font-medium uppercase tracking-wide"
                  >
                    {renderCell(h, query)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-border font-mono tabular-nums">
              {shownRows.map((row, rIdx) => (
                <tr key={rIdx} className="hover:bg-muted/20">
                  {card.columns.map((h) => (
                    <td
                      key={h}
                      className="whitespace-nowrap px-2 py-1 text-foreground"
                    >
                      {renderCell(row[h], query)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {visibleRows.length > ROWS_PER_CARD && (
        <button
          type="button"
          onClick={() => setShowAll((v) => !v)}
          className="mt-2 text-[10px] font-medium text-primary hover:underline"
        >
          {showAll
            ? `Show first ${ROWS_PER_CARD} rows`
            : `Show all ${visibleRows.length} rows`}
        </button>
      )}
      {query && visibleRows.length === 0 && !columnHit && (
        <p className="mt-2 text-[10px] text-muted-foreground">
          No rows in this table match <span className="font-mono">{query}</span>.
        </p>
      )}
      {query && columnHit && (
        <p className="mt-2 text-[10px] text-muted-foreground">
          Matched by column name.
        </p>
      )}
    </div>
  );
}

// --- internal helpers --------------------------------------------------------

interface SamplesPayload {
  disabled?: boolean;
  samples?: unknown;
  rows?: unknown;
  data?: unknown;
}

/** One entry of the f2dq ``table_samples.json`` artefact. */
interface RawSampleEntry {
  table_name?: string;
  sample_data?: unknown;
  sampled_on?: string;
}

interface SampleCardData {
  table: string;
  schema: string;
  database: string;
  fqtn: string;
  method: string;
  rowsSampled: number | null;
  sampleTime: string | null;
  /** The table's real column set — union of the sampled rows' keys. */
  columns: string[];
  rows: Record<string, unknown>[];
}

function PanelHeader({ right }: { right?: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <div className="flex items-center gap-2 text-xs uppercase tracking-wide text-muted-foreground">
        <TableProperties className="h-3.5 w-3.5" />
        <span>Table samples</span>
      </div>
      {right}
    </div>
  );
}

/**
 * ``sample_data`` is a JSON-encoded string of row objects. Accept a
 * pre-parsed array too so either shape works.
 */
function parseRows(sampleData: unknown): Record<string, unknown>[] {
  if (Array.isArray(sampleData)) {
    return sampleData.filter(
      (r): r is Record<string, unknown> => !!r && typeof r === "object",
    );
  }
  if (typeof sampleData !== "string" || !sampleData.trim()) return [];
  try {
    const parsed = JSON.parse(sampleData);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (r): r is Record<string, unknown> => !!r && typeof r === "object",
    );
  } catch {
    return [];
  }
}

/**
 * Column set for a batch of rows: the union of every row's keys, in
 * first-seen order. Sampling can return rows with slightly different
 * shapes, and hard-coding a width (the pre-fix ``slice(0, 6)``) hid
 * whatever fell past the cut — 16 columns on ``users``, 22 on
 * ``product_performance``.
 */
function columnsOf(rows: Record<string, unknown>[]): string[] {
  const seen: string[] = [];
  const set = new Set<string>();
  for (const r of rows) {
    for (const k of Object.keys(r)) {
      if (!set.has(k)) {
        set.add(k);
        seen.push(k);
      }
    }
  }
  return seen;
}

function extractSampleCards(payload: SamplesPayload | RawSampleEntry[]): SampleCardData[] {
  if (!payload) return [];

  // f2dq artefact shape — a bare array of
  // ``{ table_name, sample_data, sampled_on }`` where ``sample_data``
  // is a JSON-*encoded string* holding the array of row objects.
  if (Array.isArray(payload)) {
    const out: SampleCardData[] = [];
    for (const entry of payload) {
      if (!entry || typeof entry !== "object") continue;
      const e = entry as RawSampleEntry;
      const fqtn = stringOrEmpty(e.table_name);
      if (!fqtn) continue;
      const rows = parseRows(e.sample_data);
      const parts = fqtn.replace(/`/g, "").split(".");
      out.push({
        table: parts[parts.length - 1] || fqtn,
        schema: parts.slice(-2, -1).join("."),
        database: parts.slice(0, -2).join("."),
        fqtn,
        method: "",
        rowsSampled: rows.length || null,
        sampleTime: stringOrNull(e.sampled_on),
        columns: columnsOf(rows),
        rows,
      });
    }
    return out;
  }

  if (typeof payload !== "object") return [];
  const list: unknown[] = [];
  for (const key of ["samples", "rows", "data"] as const) {
    const v = payload[key];
    if (Array.isArray(v)) {
      list.push(...v);
      break;
    }
  }

  const out: SampleCardData[] = [];
  for (const entry of list) {
    if (!entry || typeof entry !== "object") continue;
    const e = entry as Record<string, unknown>;

    const table =
      stringOrEmpty(e.table) ||
      stringOrEmpty(e.name) ||
      stringOrEmpty(e.alias);
    const schema =
      stringOrEmpty(e.schema) ||
      stringOrEmpty(e.schema_name);
    const database = stringOrEmpty(e.database);
    const fqtn =
      stringOrEmpty(e.fqtn) ||
      [database, schema, table].filter(Boolean).join(".");
    const method =
      stringOrEmpty(e.sample_method) ||
      stringOrEmpty(e.method) ||
      guessMethod(e);
    const rowsSampled = numberOrNull(
      e.rows_sampled ?? e.rows ?? e.sample_size ?? e.row_count,
    );
    const sampleTime = stringOrNull(
      e.sample_time ?? e.sampled_at ?? e.captured_at ?? e.generated_at,
    );

    // Inner rows list — matches the renderer's first case.
    const inner = e.rows;
    let rows: Record<string, unknown>[] = [];
    if (Array.isArray(inner) && inner.length > 0 && typeof inner[0] === "object") {
      rows = inner.filter(
        (r): r is Record<string, unknown> => !!r && typeof r === "object",
      );
    } else if (Object.keys(e).length > 0 && table) {
      // Flat row — treat the entry itself as one row of preview data.
      rows = [
        Object.fromEntries(
          Object.entries(e).filter(([k]) => !RESERVED_FIELDS.has(k)),
        ),
      ];
    }

    if (!table && rows.length === 0) continue;
    out.push({
      table: table || "(unnamed)",
      schema,
      database,
      fqtn,
      method,
      rowsSampled,
      sampleTime,
      columns: columnsOf(rows),
      rows,
    });
  }
  return out;
}

/**
 * Filter cards by a free-text query.
 *
 * A table matches when its name / FQTN contains the query, when any of
 * its COLUMN NAMES does (that is how you find "which tables carry an
 * ``email`` column" — the PII / GDPR question), or when any cell value
 * does. ``matchCount`` is the total number of matching ROWS across all
 * tables, so the header can report "3 of 11 tables · 7 matching rows".
 */
function filterCards(
  cards: SampleCardData[],
  query: string,
): { cards: SampleCardData[]; matchCount: number } {
  const q = query.trim().toLowerCase();
  if (!q) return { cards, matchCount: 0 };

  const out: SampleCardData[] = [];
  let matchCount = 0;
  for (const c of cards) {
    const nameHit =
      c.table.toLowerCase().includes(q) ||
      c.fqtn.toLowerCase().includes(q) ||
      c.schema.toLowerCase().includes(q);
    const columnHit = c.columns.some((col) => col.toLowerCase().includes(q));
    const matchingRows = c.rows.filter((r) => rowMatches(r, c.columns, q));
    if (nameHit || columnHit || matchingRows.length > 0) {
      out.push(c);
      matchCount += matchingRows.length;
    }
  }
  return { cards: out, matchCount };
}

function rowMatches(
  row: Record<string, unknown>,
  columns: string[],
  query: string,
): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return columns.some((c) => cellText(row[c]).toLowerCase().includes(q));
}

/** Render one cell, highlighting the active query (if any). */
function renderCell(value: unknown, query: string): React.ReactNode {
  const text = formatCell(value);
  const q = query.trim();
  if (!q) return text;

  const lower = text.toLowerCase();
  const needle = q.toLowerCase();
  const parts: React.ReactNode[] = [];
  let i = 0;
  let key = 0;
  while (i < text.length) {
    const hit = lower.indexOf(needle, i);
    if (hit === -1) {
      parts.push(text.slice(i));
      break;
    }
    if (hit > i) parts.push(text.slice(i, hit));
    parts.push(
      <mark
        key={key++}
        className="rounded-[2px] bg-primary/25 px-0.5 text-foreground"
      >
        {text.slice(hit, hit + needle.length)}
      </mark>,
    );
    i = hit + needle.length;
  }
  return parts;
}

const RESERVED_FIELDS = new Set([
  "table",
  "name",
  "alias",
  "schema",
  "schema_name",
  "database",
  "fqtn",
  "sample_method",
  "method",
  "rows_sampled",
  "rows",
  "sample_size",
  "row_count",
  "sample_time",
  "sampled_at",
  "captured_at",
  "generated_at",
]);

function guessMethod(e: Record<string, unknown>): string {
  // Legacy payloads carried a `source` field ("head", "random",
  // "system"). Honour it when no explicit sample_method is set.
  const src = e.source;
  if (typeof src === "string" && src) return src;
  return "";
}

function cellText(v: unknown): string {
  if (v == null) return "";
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  try {
    return JSON.stringify(v) ?? "";
  } catch {
    return String(v);
  }
}

function formatCell(v: unknown): string {
  if (v == null) return "—";
  const s = cellText(v);
  return s.length > 40 ? `${s.slice(0, 37)}…` : s;
}

function stringOrNull(v: unknown): string | null {
  return typeof v === "string" && v ? v : null;
}

function stringOrEmpty(v: unknown): string {
  return typeof v === "string" ? v : "";
}

function numberOrNull(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}
